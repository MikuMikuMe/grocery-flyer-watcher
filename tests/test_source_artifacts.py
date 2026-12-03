import copy
import contextlib
from datetime import date, datetime, timedelta, timezone
import json
import io
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock
import zipfile

from grocery_flyer_watch import external_collect as c
from grocery_flyer_watch import source_artifacts as a

URL = c.ARCHIVE + '/canada/food-basics-flyer-november-26-to-december-22'
EDITION = {'starts_on': '2026-11-26', 'ends_on': '2026-12-02'}
START = datetime(2026, 12, 2, 9, 0, tzinfo=timezone.utc)
URLS = {n: c.ARCHIVE + '/uploads/pages/123/food-basics-flyer-november-26-to-december-22-' + str(n) + '.jpg' for n in range(1, 20)}
HEADER = '<p>Thu, Nov 26, 2026 - Wed, Dec 2, 2026</p>'
ALL = (HEADER + ''.join(f'<img src="{u}">' for u in URLS.values())).encode()


def image(number):
    return b'\xff\xd8\xff' + (f'fixture original page {number} '.encode() * number)


def acquire(root, batch, when=START, urls=None, get=None, run=100, limit=a.MAX_ADDITIONAL_PAGES, **options):
    urls = urls or URLS
    return a.acquire(root, batch, archive_url=URL, edition=EDITION, inventory_url=URL+'/all',
                     inventory_raw=ALL, inventory_observed_at=a.iso(when), urls=urls,
                     page_one_bytes=image(1), page_one_acquired_at=a.iso(when),
                     get=get or (lambda u: image(next(n for n, v in urls.items() if v == u))),
                     run_id=str(run), run_attempt=1, clock=lambda: when, limit=limit, **options)


def zip_bundle(directory, path, mutate=None, extras=None):
    with zipfile.ZipFile(path, 'w') as archive:
        for entry in sorted(directory.rglob('*')):
            if entry.is_file():
                member = entry.relative_to(directory).as_posix()
                raw = entry.read_bytes()
                archive.writestr(member, mutate(member, raw) if mutate else raw)
        for name, raw in (extras or {}).items():
            archive.writestr(name, raw)
    return path


class InventoryAndAcquisitionTest(unittest.TestCase):
    def test_replacement_cover_asset_is_logical_page_one_from_observed_order(self):
        url = c.ARCHIVE+'/canada/food-basics-flyer-december-3-to-91'
        # The live December 3 edition replaced its cover with asset 21. Actual
        # /all DOM order is 21, 2, ... 20: twenty logical pages, never twenty-one.
        urls = {n:c.ARCHIVE+'/uploads/pages/307058/food-basics-flyer-december-3-to-91-'+
                str(21 if n == 1 else n)+'.jpg' for n in range(1,21)}
        header = '<p>Thu, Dec 3, 2026 - Wed, Dec 9, 2026</p>'
        landing = (header+f'<img src="{urls[1]}"><a href="{url}/all">All</a>').encode()
        inventory = (header+''.join(f'<a href="{u}"><img src="{u}"></a>' for u in urls.values())).encode()
        responses = {c.ARCHIVE+'/food-basics-canada': f'<a href="{url}">Flyer</a>'.encode(),
                     url:landing, url+'/all':inventory, **{u:image(n) for n,u in urls.items()}}
        calls=[]
        def get(u):
            calls.append(u)
            return responses[u]
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            evidence=c.acquire_archive(date(2026,12,3),get,artifact_root=root,
                                       artifact_dir=root/'bundle',run_id='200',run_attempt=1)
            manifest=a.validate_manifest(root,evidence['original_pages']['manifest_path'])
            self.assertEqual(manifest['format'],a.FORMAT)
            self.assertEqual(manifest['page_numbering'],'observed_inventory_order')
            self.assertEqual(manifest['page_count'],20)
            self.assertEqual({p['page_number']:p['source_url'] for p in manifest['pages']},urls)
            self.assertEqual(sum(u in urls.values() for u in calls),20)
            self.assertEqual(evidence['archive']['page_one_url'],urls[1])
            bundle=zip_bundle(root/'bundle',root/'bundle.zip')
            extracted=a.verify_bundle(manifest,bundle,root/'read',[1,20])
            self.assertEqual([Path(p['path']).read_bytes() for p in extracted['pages']],[image(1),image(20)])

    def test_observed_order_rejects_conflicting_attributes_duplicate_and_mixed_images(self):
        cases=[f'<img src="{URLS[1]}" data-src="{URLS[2]}">',
               f'<img src="{URLS[1]}"><img src="{URLS[1]}">',
               f'<img src="{URLS[1]}"><img src="{URLS[2].replace("/123/","/456/")}">']
        for raw in cases:
            with self.subTest(raw=raw),self.assertRaises(a.ArtifactError):
                a.ordered_inventory_urls(raw.encode(),URL)

    def test_observed_all_inventory_resolves_zero_based_last_link(self):
        raw = (HEADER + f'<img src="{URLS[1]}"><a href="{URL}/all">All</a>' +
               f'<a href="{URL}/single/18">Last</a>').encode()
        responses = {c.ARCHIVE+'/food-basics-canada': f'<a href="{URL}">Flyer</a>'.encode(),
                     URL: raw, URL+'/all': ALL, **{URLS[n]: image(n) for n in URLS}}
        calls = []
        def get(url):
            calls.append(url)
            return responses[url]
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            evidence = c.acquire_archive(date(2026, 12, 2), get, artifact_root=root,
                                         artifact_dir=root/'bundle', run_id='100', run_attempt=1)
            manifest = a.validate_manifest(root, evidence['original_pages']['manifest_path'])
            self.assertEqual(manifest['page_count'], 19)
            self.assertEqual([p['page_number'] for p in manifest['pages']], list(range(1, 20)))
            self.assertEqual(manifest['format'], a.FORMAT)
            self.assertEqual(manifest['bundle']['pages'], list(range(1, 20)))
            self.assertEqual(sum(url in URLS.values() for url in calls), 19)
            self.assertEqual(evidence['archive']['page_one_sha256'], c.digest(image(1)))
            self.assertTrue((root/'bundle/manifest.json').is_file())

    def test_requires_observed_all_link_and_matching_edition(self):
        for suffix in ('', f'<a href="{URL}/all">All</a>'):
            raw = (HEADER + f'<img src="{URLS[1]}">' + suffix).encode()
            responses = {c.ARCHIVE+'/food-basics-canada': f'<a href="{URL}">Flyer</a>'.encode(),
                         URL: raw, URLS[1]: image(1), URL+'/all': ALL.replace(b'Nov 26', b'Nov 27')}
            with self.subTest(suffix=suffix), tempfile.TemporaryDirectory() as d:
                with self.assertRaises(c.CollectorError):
                    c.acquire_archive(date(2026, 12, 2), responses.__getitem__, artifact_root=Path(d),
                                      artifact_dir=Path(d)/'bundle', run_id='100', run_attempt=1)

    def test_forward_progress_reaches_page19_and_refreshes_fairly(self):
        # Legacy bounded manifests remain readable and reproducible.
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            batches = []
            for iteration in range(9):
                _, manifest = acquire(root, root/f'bundle{iteration}', START+timedelta(hours=iteration), run=100+iteration)
                batches.append(manifest['bundle']['pages'])
                self.assertLessEqual(len(manifest['bundle']['pages']), 5)
                if iteration >= 4:
                    self.assertTrue(all(p['acquisition'] for p in manifest['pages']))
                    ages = [(START+timedelta(hours=iteration)-a.timestamp(p['acquisition']['acquired_at'])).total_seconds() for p in manifest['pages']]
                    self.assertLess(max(ages), 6*3600)
            self.assertIn(19, batches[4])
            self.assertEqual(batches[1], [1, 6, 7, 8, 9])
            self.assertEqual(batches[5], [1, 4, 5, 6, 7])

    def test_gap_mixed_family_and_oversized_image_fail_closed(self):
        for urls, get in [({1:URLS[1],3:URLS[3]}, None),
                          ({1:URLS[1],2:URLS[2].replace('/123/', '/456/')}, None),
                          ({1:URLS[1],2:URLS[2]}, lambda u: b'\xff\xd8\xff' + b'x'*a.MAX_PAGE_BYTES)]:
            with self.subTest(urls=urls), tempfile.TemporaryDirectory() as d:
                with self.assertRaises(a.ArtifactError):
                    acquire(Path(d), Path(d)/'bundle', urls=urls, get=get)
                self.assertFalse(list((Path(d)/'data').rglob('*.json')))

    def test_future_cache_is_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            acquire(root, root/'future', START+timedelta(hours=1))
            with self.assertRaisesRegex(a.ArtifactError, 'future_page_inventory'):
                acquire(root, root/'now', START, run=101)

    def test_explicit_reacquisition_is_bounded_and_overrides_cache_order(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            _, manifest = acquire(root, root/'bundle')
            previous = {p['page_number']:p for p in manifest['pages'] if p['acquisition'] is not None}
            chosen = a.choose_pages(URLS, previous, START, requested=[4,19])
            self.assertEqual(chosen, [4,19,6,7])
            for request in ([4,4], [20], [2,3,4,5,6]):
                with self.assertRaises(a.ArtifactError):
                    a.choose_pages(URLS, previous, START, requested=request)

    def test_cli_legacy_mode_and_required_handoff_fail_closed(self):
        source = {'format':'external-source-evidence-v1','retailer_id':'food-basics',
                  'edition':EDITION, 'archive':{'url':URL,'sha256':'a'*64,
                  'page_one_url':URLS[1],'page_one_sha256':c.digest(image(1))},
                  'market_verified':False,'coverage_complete':False,'gmail_authorized':False}
        batch = {'format':'external-candidate-batch-v1','retailer_id':'food-basics','edition':EDITION,
                 'archive':source['archive'], 'grid':{'url':c.GRID,'sha256':'b'*64},
                 'offers':[{'name':'Example oranges'}], **{k:False for k in a.AUTHORITY}}
        for env, required, expected in [({},False,0), ({},True,2), ({'GITHUB_RUN_ID':'100'},False,2)]:
            with self.subTest(env=env, required=required), tempfile.TemporaryDirectory() as d:
                argv = ['external_collect.py','--root',d] + (['--require-source-artifacts'] if required else [])
                with mock.patch.dict(os.environ,env,clear=True), mock.patch('sys.argv',argv), \
                        mock.patch.object(c,'acquire_archive',return_value=source) as acquire_mock, \
                        mock.patch.object(c,'collect',return_value=batch), contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(c.main(), expected)
                    self.assertEqual(acquire_mock.call_count, int(expected==0))


class CompleteEditionTest(unittest.TestCase):
    def test_one_invocation_acquires_and_refreshes_all19_with_legacy_history(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            legacy_path, legacy = acquire(root, root/'legacy')
            legacy_bytes = legacy_path.read_bytes()
            self.assertEqual(legacy['format'], a.LEGACY_FORMAT)
            called = []
            def get(url):
                n = next(n for n, u in URLS.items() if u == url)
                called.append(n)
                return image(n)
            for run, hours in [(101, 2), (102, 4)]:
                when = START + timedelta(hours=hours)
                called.clear()
                path, manifest = acquire(root, root/str(run), when, get=get, run=run,
                                         limit=None, requested=[19])
                self.assertEqual(manifest['format'], a.FORMAT)
                self.assertEqual(manifest['bundle']['pages'], list(range(1, 20)))
                self.assertEqual(called[0], 19)
                self.assertEqual(sorted(called), list(range(2, 20)))
                self.assertEqual(len(called), 18)
                for page in manifest['pages']:
                    self.assertEqual(page['acquisition']['acquired_at'], a.iso(when))
                    self.assertEqual(page['acquisition']['artifact']['run_id'], str(run))
                    self.assertEqual(page['acquisition']['content_sha256'], a.digest(image(page['page_number'])))
                self.assertEqual(a.read_manifest(path), manifest)
                for key in a.AUTHORITY:
                    self.assertIs(manifest[key], False)
            self.assertEqual(legacy_path.read_bytes(), legacy_bytes)

    def test_page_failure_never_publishes_partial_full_edition(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            old_path, _ = acquire(root, root/'old')
            before = old_path.read_bytes()
            def get(url):
                n = next(n for n, u in URLS.items() if u == url)
                if n == 10:
                    raise OSError('synthetic page outage')
                return image(n)
            with self.assertRaises(OSError):
                acquire(root, root/'failed', START+timedelta(hours=2), get=get, run=101, limit=None)
            self.assertFalse((root/'failed/manifest.json').exists())
            self.assertEqual(list((root/'data').rglob('*.json')), [old_path])
            self.assertEqual(old_path.read_bytes(), before)

    def test_total_byte_and_elapsed_budgets_fail_without_handoff(self):
        for budget in ('bytes', 'time'):
            with self.subTest(budget=budget), tempfile.TemporaryDirectory() as d:
                root = Path(d)
                elapsed = [0]
                def get(url):
                    n = next(n for n, u in URLS.items() if u == url)
                    if budget == 'time':
                        elapsed[0] += 110
                    return image(n)
                with mock.patch.object(a, 'MAX_EDITION_BYTES', 250 if budget == 'bytes' else a.MAX_EDITION_BYTES):
                    with self.assertRaisesRegex(a.ArtifactError, f'edition_{"byte" if budget == "bytes" else "time"}_budget_exceeded'):
                        acquire(root, root/'failed', get=get, limit=None, monotonic=lambda: elapsed[0])
                self.assertFalse((root/'failed/manifest.json').exists())
                self.assertFalse(list((root/'data').rglob('*.json')))

    def test_inventory_larger_than_limit_is_rejected_not_truncated(self):
        raw = ALL + f'<img src="{URLS[1].replace("-1.jpg", "-65.jpg")}">'.encode()
        with self.assertRaisesRegex(c.CollectorError, 'excessive_original_pages'):
            c.page_urls(raw)

    def test_v2_rejects_partial_cached_or_over_budget_edition_claim(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            _, legacy = acquire(root, root/'legacy')
            partial = copy.deepcopy(legacy)
            partial['format'] = a.COMPLETE_V2_FORMAT
            with self.assertRaisesRegex(a.ArtifactError, 'incomplete_edition_bundle'):
                a.validate_value(partial)
            _, full = acquire(root, root/'full', limit=None, run=101)
            old = copy.deepcopy(full)
            old['pages'][10]['acquisition']['acquired_at'] = a.iso(START-timedelta(minutes=6))
            with self.assertRaisesRegex(a.ArtifactError, 'window_exceeded'):
                a.validate_value(old)
            oversized = copy.deepcopy(full)
            for page in oversized['pages']:
                page['acquisition']['byte_count'] = a.MAX_PAGE_BYTES
            with self.assertRaisesRegex(a.ArtifactError, 'byte_budget_exceeded'):
                a.validate_value(oversized)

    def test_v3_requires_actual_inventory_order_and_explicit_numbering(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            reversed_urls=dict(enumerate(reversed(list(URLS.values())),1))
            with self.assertRaisesRegex(a.ArtifactError,'observed_inventory_order_mismatch'):
                acquire(root,root/'wrong',urls=reversed_urls,limit=None)
            self.assertFalse((root/'wrong').exists())
            _,full=acquire(root,root/'full',limit=None)
            for key,value in [('page_numbering','asset_suffix'),('page_numbering',None)]:
                wrong=copy.deepcopy(full)
                if value is None:del wrong[key]
                else:wrong[key]=value
                with self.assertRaises(a.ArtifactError):a.validate_value(wrong)
            duplicate=copy.deepcopy(full)
            duplicate['pages'][1]['source_url']=duplicate['pages'][0]['source_url']
            with self.assertRaisesRegex(a.ArtifactError,'mixed_original_page_family'):
                a.validate_value(duplicate)

    def test_existing_v2_is_complete_and_keeps_strict_asset_numbering(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            _,full=acquire(root,root/'full',limit=None)
            old=copy.deepcopy(full)
            old['format']=a.COMPLETE_V2_FORMAT
            del old['page_numbering']
            self.assertTrue(a.is_complete_format(old['format']))
            self.assertTrue(a.is_complete_format(full['format']))
            self.assertFalse(a.is_complete_format(a.LEGACY_FORMAT))
            self.assertEqual(a.validate_value(old),old)
            raw=a.canonical(old);path=root/(a.digest(raw)+'.json');path.write_bytes(raw)
            self.assertEqual(a.read_manifest(path),old)
            old['pages'][0]['source_url']=old['pages'][0]['source_url'].replace('-1.jpg','-21.jpg')
            with self.assertRaisesRegex(a.ArtifactError,'mixed_original_page_family'):
                a.validate_value(old)

    def test_existing_artifact_directory_is_not_mixed_with_another_run(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            _, first = acquire(root, root/'bundle', limit=None)
            original = (root/'bundle/manifest.json').read_bytes()
            with self.assertRaisesRegex(a.ArtifactError, 'artifact_output_exists'):
                acquire(root, root/'bundle', START+timedelta(hours=2), run=101, limit=None)
            self.assertEqual((root/'bundle/manifest.json').read_bytes(), original)
            self.assertEqual(a.validate_value(json.loads(original)), first)

    def test_full_bundle_extracts_last_page_and_checks_unselected_bytes(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            _, manifest = acquire(root, root/'bundle', limit=None)
            archive = zip_bundle(root/'bundle', root/'full.zip')
            result = a.verify_bundle(manifest, archive, root/'review', [9, 19])
            self.assertEqual([Path(p['path']).read_bytes() for p in result['pages']], [image(9), image(19)])
            self.assertTrue(all(p['acquired_at'] == a.iso(START) for p in result['pages']))
            tampered = zip_bundle(root/'bundle', root/'bad.zip', mutate=lambda name, raw:
                                  raw[:-1]+b'X' if name.startswith('pages/0019-') else raw)
            with self.assertRaisesRegex(a.ArtifactError, 'digest_mismatch'):
                a.verify_bundle(manifest, tampered, root/'bad-review', [3])
            self.assertFalse((root/'bad-review').exists())


class ArtifactConsumerTest(unittest.TestCase):
    def test_connector_zip_roundtrip_preserves_actual_acquisition_time(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            path, manifest = acquire(root, root/'bundle')
            archive = zip_bundle(root/'bundle', root/'actual-downloaded.zip')
            result = a.verify_bundle(a.read_manifest(path), archive, root/'review', [3, 4])
            self.assertEqual([Path(p['path']).read_bytes() for p in result['pages']], [image(3), image(4)])
            self.assertEqual([p['acquired_at'] for p in result['pages']], [a.iso(START)]*2)
            self.assertEqual(result['source_freshness'], 'measure_from_acquired_at')
            for field in a.AUTHORITY:
                self.assertIs(result[field], False)
            # Idempotent exact extraction; the decoder never alters source bytes.
            self.assertEqual(a.verify_bundle(manifest, archive, root/'review', [3,4]), result)

    def test_cached_page_can_be_recovered_from_its_own_prior_artifact(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            _, old = acquire(root, root/'old')
            old_zip = zip_bundle(root/'old', root/'old.zip')
            _, latest = acquire(root, root/'new', START+timedelta(hours=1), run=101)
            result = a.verify_bundle(latest, old_zip, root/'review', [3,4])
            self.assertEqual(result['artifact_name'], old['bundle']['name'])
            self.assertEqual(result['pages'][0]['acquired_at'], a.iso(START))

    def test_tampered_bytes_wrong_bundle_and_unexpected_paths_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            _, first = acquire(root, root/'first')
            _, second = acquire(root, root/'second', START+timedelta(hours=1), run=101)
            archives = [zip_bundle(root/'first', root/'tampered.zip',
                                   mutate=lambda name, raw: raw[:-1]+b'X' if name.endswith('.jpg') else raw),
                        zip_bundle(root/'first', root/'traversal.zip', extras={'../escape': b'bad'}),
                        zip_bundle(root/'second', root/'wrong.zip')]
            for archive in archives:
                with self.subTest(archive=archive), self.assertRaises(a.ArtifactError):
                    a.verify_bundle(first, archive, root/'review', [3,4])
            self.assertFalse((root/'review').exists())

    def test_manifest_authority_count_provenance_and_digest_validation(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            path, manifest = acquire(root, root/'bundle')
            mutations = [lambda v:v.update(page_count=18), lambda v:v.update(coverage_complete=True),
                         lambda v:v['pages'][2]['acquisition']['artifact'].update(run_id='101'),
                         lambda v:v['pages'][2]['acquisition'].update(acquired_at=a.iso(START+timedelta(hours=1))),
                         lambda v:v['pages'][2].update(source_url=URLS[3].replace('https:', 'http:'))]
            for change in mutations:
                invalid = copy.deepcopy(manifest)
                change(invalid)
                with self.assertRaises(a.ArtifactError):
                    a.validate_value(invalid)
            path.write_bytes(path.read_bytes()+b' ')
            with self.assertRaisesRegex(a.ArtifactError, 'digest_mismatch'):
                a.read_manifest(path)

    def test_expired_or_missing_artifact_does_not_turn_metadata_into_bytes(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            _, manifest = acquire(root, root/'bundle')
            with self.assertRaises(OSError):
                a.verify_bundle(manifest, root/'provider-artifact-expired.zip', root/'review', [3])
            self.assertFalse((root/'review').exists())


if __name__ == '__main__':
    unittest.main()

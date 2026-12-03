import json
import copy
import contextlib
import io
import os
import tempfile
import unittest
from unittest import mock
from datetime import date
from pathlib import Path
from grocery_flyer_watch import external_collect as c

TODAY=date(2026,11,26)
URL=c.ARCHIVE+'/canada/food-basics-flyer-november-26-to-december-22'
IMG=c.ARCHIVE+'/uploads/pages/123/food-basics-flyer-november-26-to-december-22-1.jpg'
INDEX=f'<a href="{URL}">Food Basics</a>'.encode()
PAGE=f'<p>Thu, Nov 26, 2026 - Wed, Dec 2, 2026</p><img src="{IMG}">'.encode()
LIST={'flyers':[{'id':12,'merchant':'Food Basics','valid_from':'2026-11-26','valid_to':'2026-12-02'}]}
ITEM={'id':3,'name':'Example oranges','current_price':2.99,'price_text':'2.99','description':'3 lb','valid_from':'2026-11-26','valid_to':'2026-12-02'}

def fixture(url):
    return {c.ARCHIVE+'/food-basics-canada':INDEX,URL:PAGE,IMG:b'\xff\xd8\xfffake fixture',c.FLIPP+'/flipp/flyers'+c.QUERY:json.dumps(LIST).encode(),c.FLIPP+'/flipp/flyers/12'+c.QUERY:json.dumps({'items':[ITEM]}).encode()}[url]

class CollectorTest(unittest.TestCase):
    def test_pipeline_and_idempotency(self):
        b=c.collect(TODAY,fixture)
        self.assertEqual(b['offers'][0]['price_field_cad'],'2.99')
        self.assertEqual(b['archive']['page_one_sha256'],c.digest(fixture(IMG)))
        for k in ('market_verified','coverage_complete','quality_authorized','publication_authorized','gmail_authorized'):
            self.assertIs(b[k],False)
        with tempfile.TemporaryDirectory() as d:
            p,new=c.persist(b,Path(d)); self.assertTrue(new)
            self.assertEqual(c.persist(b,Path(d)),(p,False))
            p.write_text('conflict')
            with self.assertRaises(c.CollectorError): c.persist(b,Path(d))
    def test_stale_dates(self):
        with self.assertRaises(c.CollectorError): c.collect(date(2026,12,3),fixture)
    def test_wrong_region_not_claimed(self):
        b=c.collect(TODAY,fixture); self.assertFalse(b['market_verified'])
    def test_ambiguous_flyer(self):
        def get(url):
            if url==c.FLIPP+'/flipp/flyers'+c.QUERY:
                return json.dumps({'flyers':[LIST['flyers'][0],dict(LIST['flyers'][0],id=13)]}).encode()
            return fixture(url)
        with self.assertRaisesRegex(c.CollectorError,'ambiguous'): c.collect_syndicated(TODAY,get)
    def test_no_valid_rows(self):
        for value in ('SAVE $3','2/$5',float('inf'),True):
            self.assertIsNone(c.price(value))
        with self.assertRaises(c.CollectorError): c.extract_candidates(b'{"items":[]}', '2026-11-26','2026-12-02')
    def test_invalid_item_and_private_text(self):
        raw=json.dumps({'items':[dict(ITEM,name='private@example.com'),ITEM]}).encode()
        self.assertEqual(len(c.extract_candidates(raw,'2026-11-26','2026-12-02')),1)
    def test_conflicting_rows(self):
        with self.assertRaises(c.CollectorError): c.extract_candidates(json.dumps([ITEM,dict(ITEM,current_price=3.99)]).encode(),'2026-11-26','2026-12-02')
    def test_url_allowlist(self):
        with self.assertRaises(c.CollectorError): c.fetch('https://example.invalid/')
    def test_timestamp_timezone(self):
        self.assertEqual(c.datepart('2026-12-03T04:59:59Z'),'2026-12-02')

    def test_response_byte_limit_and_slow_body_deadline(self):
        class Response:
            def __init__(self, raw, clock, delay=0):
                self.raw, self.clock, self.delay, self.reads = raw, clock, delay, 0
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False
            def read1(self, size):
                self.reads += 1
                self.clock[0] += self.delay
                out, self.raw = self.raw[:size], self.raw[size:]
                return out
        for raw, delay, code in [(b'x'*11, 0, 'invalid_response_size'),
                                 (b'body', 2, 'edition_time_budget_exceeded')]:
            with self.subTest(code=code):
                clock = [0]
                response = Response(raw, clock, delay)
                with mock.patch.object(c.urllib.request, 'build_opener') as factory:
                    factory.return_value.open.return_value = response
                    with self.assertRaisesRegex(c.CollectorError, code):
                        c.fetch(IMG, max_bytes=10, deadline=1, monotonic=lambda: clock[0])
                    self.assertEqual(factory.return_value.open.call_args.kwargs['timeout'], 1)
                self.assertEqual(response.reads, 1)

class FallbackTests(unittest.TestCase):
    GRID=b'<h2>Top 20 Food Basics Meat, Produce &amp; Grocery Specials (Nov 26 - Dec 2)</h2><h3>Example oranges</h3><p>3 lb</p><span>$2.99 each</span><h3>Example bananas</h3><p>2/$5</p><h3>Example apples</h3><p>$1.99/lb</p><p>Avg. $2.99/lb</p><h2>Other flyers</h2><h3>Other</h3><p>$5.99 each</p>'
    def test_grid(self):
        rows=c.grid_candidates(self.GRID,'2026-11-26','2026-12-02')
        self.assertEqual([(x['name'],x['price_text']) for x in rows],[('Example oranges','$2.99 each')])
    def test_grid_stale(self):
        with self.assertRaises(c.CollectorError): c.grid_candidates(self.GRID,'2026-11-19','2026-11-25')
    def test_fixed_fallback(self):
        def get(url):
            if url==c.FLIPP+'/flipp/flyers'+c.QUERY:
                raise c.CollectorError('blocked')
            if url==c.GRID: return self.GRID
            return fixture(url)
        b=c.collect(TODAY,get)
        self.assertIn('grid',b); self.assertFalse(b['market_verified']); self.assertFalse(b['gmail_authorized'])

    @staticmethod
    def section(interval, name='Current oranges', amount='2.99'):
        return (f'<h2>Top 20 Food Basics Specials ({interval})</h2>'
                f'<h3>{name}</h3><p>3 lb</p><span>${amount} each</span>')

    def test_each_section_owns_only_its_edition_rows_in_both_orders(self):
        current = self.section('Nov 26 - Dec 2')
        future = self.section('Dec 3 - Dec 9', 'Future apples')
        for raw in (current+future, future+current):
            with self.subTest(raw=raw):
                rows = c.grid_candidates(raw.encode(), '2026-11-26', '2026-12-02')
                self.assertEqual([row['name'] for row in rows], ['Current oranges'])

    def test_supported_heading_formats_and_year_boundaries(self):
        cases = [('November 26 - December 2', '2026-11-26', '2026-12-02'),
                 ('NOV. 26 – DEC. 2', '2026-11-26', '2026-12-02'),
                 ('Nov 26, 2026 — Dec 2, 2026', '2026-11-26', '2026-12-02'),
                 ('Dec 3 - 9, 2026', '2026-12-03', '2026-12-09'),
                 ('December 31 - January 6', '2026-12-31', '2027-01-06'),
                 ('Dec 31, 2026 - Jan 6', '2026-12-31', '2027-01-06'),
                 ('Dec 31 - Jan 6, 2027', '2026-12-31', '2027-01-06'),
                 ('Dec 31, 2026 - Jan 6, 2027', '2026-12-31', '2027-01-06')]
        for interval, first, last in cases:
            with self.subTest(interval=interval):
                rows = c.grid_candidates(self.section(interval).encode(), first, last)
                self.assertEqual([row['name'] for row in rows], ['Current oranges'])

    def test_explicit_other_year_never_borrows_current_year(self):
        raw = self.section('Nov 26, 2025 - Dec 2, 2025').encode()
        with self.assertRaisesRegex(c.CollectorError, 'grid_edition_mismatch'):
            c.grid_candidates(raw, '2026-11-26', '2026-12-02')

    def test_duplicate_target_sections_reuse_only_identical_rows(self):
        current = self.section('Nov 26 - Dec 2')
        rows = c.grid_candidates((current+current).encode(), '2026-11-26', '2026-12-02')
        self.assertEqual(len(rows), 1)
        for other in (self.section('November 26 - December 2', amount='3.99'),
                      self.section('Nov 26 - Dec 2', name='Other regional oranges')):
            with self.assertRaisesRegex(c.CollectorError, 'grid_conflicting_sections'):
                c.grid_candidates((current+other).encode(), '2026-11-26', '2026-12-02')

    def test_hidden_and_unrelated_sections_do_not_supply_rows_or_dates(self):
        future = self.section('Dec 3 - Dec 9', 'Hidden future item')
        current = self.section('Nov 26 - Dec 2')
        for before in (f'<nav>{future}</nav>', f'<div hidden><span>{future}</span></div>',
                       f'<div aria-hidden="true">{future}</div>',
                       f'<div style="display: none">{future}</div>',
                       f'<template>{future}</template>', f'<script>{future}</script>'):
            raw = before+current+'<h2>Other retailer</h2><h3>Wrong item</h3><p>$1.99 each</p>'
            with self.subTest(before=before):
                self.assertEqual([r['name'] for r in c.grid_candidates(raw.encode(), '2026-11-26', '2026-12-02')],
                                 ['Current oranges'])

    def test_failure_codes_distinguish_missing_unparseable_and_ambiguous_dates(self):
        cases = [(b'<h2>Other retailer</h2>', '2026-11-26', '2026-12-02', 'grid_heading_missing'),
                 (self.section('November nonsense').encode(), '2026-11-26', '2026-12-02', 'grid_heading_unparseable'),
                 (self.section('Dec 31 - 6').encode(), '2026-12-31', '2027-01-06', 'grid_heading_unparseable'),
                 (self.section('Dec 31 - Jan 6').encode(), '2024-07-01', '2024-07-07', 'grid_edition_ambiguous')]
        for raw, first, last, code in cases:
            with self.subTest(code=code), self.assertRaisesRegex(c.CollectorError, code):
                c.grid_candidates(raw, first, last)

    def test_observation_contains_bounded_source_claims_without_raw_heading(self):
        raw = self.section('Dec 3 - Dec 9').replace('Specials', 'Specials private@example.com').encode()
        observations = []
        with self.assertRaisesRegex(c.CollectorError, 'grid_edition_mismatch'):
            c.grid_candidates(raw, '2026-11-26', '2026-12-02', observe=observations.append)
        observed = observations[0]
        self.assertEqual(observed['url'], c.GRID)
        self.assertEqual(observed['sha256'], c.digest(raw))
        self.assertEqual(observed['expected_edition'], {'starts_on':'2026-11-26', 'ends_on':'2026-12-02'})
        self.assertEqual(observed['sections'][0]['edition'], {'starts_on':'2026-12-03', 'ends_on':'2026-12-09'})
        self.assertNotIn('private@example.com', json.dumps(observed))
        self.assertNotIn('heading', observed['sections'][0])

    def test_cli_preserves_source_and_observation_when_candidates_fail(self):
        source = c.acquire_archive(TODAY, fixture)
        original_collect = c.collect
        raw = self.section('Dec 3 - Dec 9').encode()
        def get(url):
            if url == c.FLIPP+'/flipp/flyers'+c.QUERY:
                raise c.CollectorError('HTTP_404')
            if url == c.GRID:
                return raw
            raise AssertionError(url)
        def collect(today, evidence, candidate_source):
            return original_collect(today, get=get, evidence=evidence, candidate_source=candidate_source)
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {}, clear=True), \
                mock.patch('sys.argv', ['external_collect.py', '--root', d]), \
                mock.patch.object(c, 'acquire_archive', return_value=source), \
                mock.patch.object(c, 'collect', side_effect=collect), contextlib.redirect_stdout(io.StringIO()) as stdout:
            self.assertEqual(c.main(), 2)
            events = [json.loads(line) for line in stdout.getvalue().splitlines()]
            self.assertEqual([e['status'] for e in events], ['source_evidence_ready', 'blocked'])
            saved = c.load_record(Path(events[0]['path']))
            self.assertEqual(saved['candidate_source_observation']['sha256'], c.digest(raw))
            self.assertEqual(saved['archive'], source['archive'])
            self.assertFalse(saved['gmail_authorized'])
            self.assertFalse(list((Path(d)/'data/external-candidates').rglob('*.json')))

    def test_production_default_uses_grid_and_legacy_requires_cli_opt_in(self):
        original_collect=c.collect
        for mode in (None, 'legacy-syndicated'):
            with self.subTest(mode=mode),tempfile.TemporaryDirectory() as d:
                source=c.acquire_archive(TODAY,fixture)
                calls=[]
                def get(url):
                    calls.append(url)
                    if url==c.GRID:return self.GRID
                    return fixture(url)
                def collect(today,evidence,candidate_source):
                    return original_collect(today,get=get,evidence=evidence,candidate_source=candidate_source)
                argv=['external_collect.py','--root',d]
                if mode:argv+=['--candidate-source',mode]
                with mock.patch.dict(os.environ,{},clear=True),mock.patch('sys.argv',argv), \
                        mock.patch.object(c,'acquire_archive',return_value=source), \
                        mock.patch.object(c,'collect',side_effect=collect),contextlib.redirect_stdout(io.StringIO()) as stdout:
                    self.assertEqual(c.main(),0)
                events=[json.loads(line) for line in stdout.getvalue().splitlines()]
                candidate=c.load_record(Path(next(e['path'] for e in events if e['status']=='candidate_ready')))
                if mode is None:
                    self.assertEqual(calls,[c.GRID])
                    self.assertIn('grid',candidate)
                    self.assertNotIn('syndicated',candidate)
                else:
                    self.assertEqual(calls,[c.FLIPP+'/flipp/flyers'+c.QUERY,c.FLIPP+'/flipp/flyers/12'+c.QUERY])
                    self.assertIn('syndicated',candidate)
                for key in ('market_verified','coverage_complete','quality_authorized','publication_authorized','gmail_authorized'):
                    self.assertIs(candidate[key],False)

    def test_invalid_source_mode_fails_before_network(self):
        get=mock.Mock(side_effect=AssertionError('no network expected'))
        with self.assertRaisesRegex(c.CollectorError,'unsupported_candidate_source'):
            c.collect(TODAY,get=get,candidate_source='unknown')
        get.assert_not_called()

class HandoffTests(unittest.TestCase):
    def test_volatile_html_hashes_do_not_create_duplicates(self):
        b=c.collect(TODAY,fixture)
        with tempfile.TemporaryDirectory() as d:
            root=Path(d); p,_=c.persist(b,root)
            b['archive']['sha256']='a'*64; b['syndicated']['sha256']='b'*64
            self.assertEqual(c.persist(b,root),(p,False))
            b['archive']['page_one_sha256']='c'*64
            self.assertTrue(c.persist(b,root)[1])
    def test_packet_initial_and_conservative_comparison(self):
        b=c.collect(TODAY,fixture)
        b['offers'][0]['price_text']='$2.99 each'
        with tempfile.TemporaryDirectory() as d:
            root=Path(d); p,_=c.persist(b,root)
            packet=c.build_packet(root,p)
            self.assertEqual(packet['comparison_status'],'initial_candidate_baseline')
            self.assertFalse(packet['gmail_authorized'])
            b['edition']={'starts_on':'2026-12-03','ends_on':'2026-12-09'}
            b['offers'][0].update(price_field_cad='2.49',price_text='$2.49 each',valid_from='2026-12-03',valid_to='2026-12-09')
            p,_=c.persist(b,root)
            packet=c.build_packet(root,p)
            self.assertEqual(packet['matched_rows'],1)
            self.assertEqual(packet['candidate_price_changes'][0]['previous_price_cad'],'2.99')
            self.assertFalse(packet['market_verified'])
            self.assertTrue(c.persist(packet,root)[1])
    def test_no_comparison_on_missing_pack_or_conditional(self):
        r={'name':'Example item','description':'product','price_field_cad':'2.99','price_text':'$2.99 each'}
        self.assertIsNone(c.comparable_key(r))
        r['description']='300 g member price';self.assertIsNone(c.comparable_key(r))
        r['description']='300 g';r['price_field_cad']='3.99';self.assertIsNone(c.comparable_key(r))


class SnapshotReconciliationTests(unittest.TestCase):
    @staticmethod
    def row(name='Example oranges', amount='2.99', **extra):
        row={'name':name,'description':'3 lb','price_field_cad':amount,
             'price_text':f'${amount} each','valid_from':None,'valid_to':None}
        row.update(extra)
        return row

    @staticmethod
    def batch(rows, starts='2026-11-26', ends='2026-12-02'):
        batch=c.collect(TODAY,fixture)
        batch['edition']={'starts_on':starts,'ends_on':ends}
        batch['offers']=rows
        return batch

    def packet(self, root, rows):
        current=self.batch(rows,'2026-12-03','2026-12-09')
        path,_=c.persist(current,root)
        return c.build_packet(root,path)

    def assert_non_authorizing(self, packet):
        self.assertEqual(packet['format'],'external-review-packet-v1')
        for key in ('market_verified','coverage_complete','quality_authorized','publication_authorized','gmail_authorized'):
            self.assertIs(packet[key],False)

    def test_production_snapshots_reconcile_without_rewriting_history(self):
        repository=Path(__file__).resolve().parents[1]
        edition=repository/'data/external-candidates/food-basics/2026-11-26_2026-12-02'
        hashes=('4c31fc043e7de44c030aa7942ee4f37413d4b693ff2152d3fae6219ecda02937',
                '6fd2296f7f5d152b249ca3f743ad416a29edad263948c79880ff6f7286ffd3b9')
        batches=[c.load_record(edition/(h+'.json')) for h in hashes]
        self.assertEqual([len(b['offers']) for b in batches],[19,19])
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            paths=[c.persist(b,root)[0] for b in batches]
            original={path:path.read_bytes() for path in paths}
            current=copy.deepcopy(batches[1])
            current['edition']={'starts_on':'2026-12-03','ends_on':'2026-12-09'}
            for row in current['offers']:
                if row['name']=='GREEN BEANS':
                    row.update(price_field_cad='3.50',price_text='$3.50 each')
            path,_=c.persist(current,root)
            packet=c.build_packet(root,path)
            expected=sorted(str(p.relative_to(root)) for p in paths)
            self.assertEqual(packet['comparison_status'],'candidate_comparison_only')
            self.assertEqual(packet['matched_rows'],8)
            self.assertEqual(packet['prior_candidate_paths'],expected)
            self.assertIsNone(packet['prior_candidate_path'])
            self.assertEqual(packet['prior_candidate_conflicts'],[])
            self.assertEqual(len(packet['candidate_price_changes']),1)
            change=packet['candidate_price_changes'][0]
            self.assertEqual((change['name'],change['previous_price_cad'],change['current_price_cad']),('green beans','3.88','3.50'))
            self.assertEqual(change['prior_candidate_paths'],expected)
            self.assert_non_authorizing(packet)
            self.assertEqual({p:p.read_bytes() for p in paths},original)

    def test_conflicting_prices_quarantine_only_the_affected_identity(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            a,_=c.persist(self.batch([self.row(),self.row('Example apples','4.99')]),root)
            b,_=c.persist(self.batch([self.row(amount='3.49'),self.row('Example apples','4.99')]),root)
            packet=self.packet(root,[self.row(amount='2.49'),self.row('Example apples','3.99')])
            self.assertEqual(packet['comparison_status'],'candidate_comparison_only')
            self.assertEqual(packet['matched_rows'],1)
            self.assertEqual([x['name'] for x in packet['candidate_price_changes']],['example apples'])
            conflict=packet['prior_candidate_conflicts'][0]
            self.assertEqual(conflict['name'],'example oranges')
            self.assertEqual(conflict['reason'],'conflicting_candidate_prices')
            self.assertEqual(conflict['observations'],[
                {'price_cad':'2.99','candidate_paths':[str(a.relative_to(root))]},
                {'price_cad':'3.49','candidate_paths':[str(b.relative_to(root))]}])
            self.assert_non_authorizing(packet)

    def test_intra_snapshot_conflict_is_not_lost_during_reconciliation(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            c.persist(self.batch([self.row(),self.row(amount='3.49')]),root)
            c.persist(self.batch([self.row()]),root)
            packet=self.packet(root,[self.row(amount='2.49')])
            self.assertEqual(packet['matched_rows'],0)
            self.assertEqual(packet['candidate_price_changes'],[])
            self.assertEqual(len(packet['prior_candidate_conflicts']),1)
            self.assertEqual(len(packet['prior_candidate_conflicts'][0]['observations'][0]['candidate_paths']),2)

    def test_missing_conditional_malformed_and_out_of_edition_rows_are_not_compared(self):
        variants=[None,{},self.row(description=None),self.row(description='produce'),
                  self.row(description='3 lb member price'),self.row(sale_story='when you buy 2'),
                  self.row(price_text='$2.99 each / $1.99 member'),self.row(brand={}),
                  self.row(valid_from='2026-11-01'),self.row(valid_to='2026-12-10'),
                  self.row(valid_from='not-a-date'),self.row(valid_from=123)]
        for row in variants:
            with self.subTest(row=row),tempfile.TemporaryDirectory() as d:
                root=Path(d)
                c.persist(self.batch([row,self.row('Example apples','4.99')]),root)
                packet=self.packet(root,[self.row(amount='2.49'),self.row('Example apples','3.99')])
                self.assertEqual(packet['matched_rows'],1)
                self.assertEqual([x['name'] for x in packet['candidate_price_changes']],['example apples'])
                self.assert_non_authorizing(packet)

    def test_source_scope_market_and_channel_must_match(self):
        for field,value in [('market_lookup','Ottawa, Ontario, Canada'),('channel','online'),('scope','other-region')]:
            with self.subTest(field=field),tempfile.TemporaryDirectory() as d:
                root=Path(d)
                old=self.batch([self.row()]);old[field]=value
                c.persist(old,root)
                packet=self.packet(root,[self.row(amount='2.49')])
                self.assertEqual(packet['comparison_status'],'initial_candidate_baseline')
                self.assertEqual(packet['prior_candidate_paths'],[])
        for mutation in ('query','source_scope','different_family'):
            with self.subTest(mutation=mutation),tempfile.TemporaryDirectory() as d:
                root=Path(d)
                old=self.batch([self.row()])
                if mutation=='query':
                    old['syndicated']['url']=old['syndicated']['url'].replace('K7L','K1A')
                elif mutation=='source_scope':
                    old['syndicated']['scope']='other-region'
                else:
                    old['grid']={'url':c.GRID,'scope':'featured_only_region_unverified'}
                    del old['syndicated']
                c.persist(old,root)
                packet=self.packet(root,[self.row(amount='2.49')])
                self.assertEqual(packet['matched_rows'],0)
                self.assertEqual(packet['prior_candidate_paths'],[])

    def test_mismatched_prior_edition_ranges_are_not_fused(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            c.persist(self.batch([self.row()]),root)
            c.persist(self.batch([self.row()],starts='2026-11-27'),root)
            packet=self.packet(root,[self.row(amount='2.49')])
            self.assertEqual(packet['comparison_status'],'ambiguous_previous_candidate_edition')
            self.assertEqual(len(packet['prior_candidate_paths']),2)
            self.assertEqual(packet['matched_rows'],0)
            self.assertEqual(packet['candidate_price_changes'],[])
            self.assert_non_authorizing(packet)

    def test_malformed_prior_source_url_does_not_poison_valid_comparison(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            valid,_=c.persist(self.batch([self.row()]),root)
            malformed=self.batch([self.row(amount='3.49')])
            malformed['syndicated']['url']='https://['
            c.persist(malformed,root)
            packet=self.packet(root,[self.row(amount='2.49')])
            self.assertEqual(packet['comparison_status'],'candidate_comparison_only')
            self.assertEqual(packet['matched_rows'],1)
            self.assertEqual(packet['prior_candidate_paths'],[str(valid.relative_to(root))])
            self.assertEqual(packet['candidate_price_changes'][0]['previous_price_cad'],'2.99')
            self.assert_non_authorizing(packet)

    def test_same_overlapping_and_invalid_editions_do_not_supply_a_baseline(self):
        variants=[('2026-12-03','2026-12-09'),('2026-11-27','2026-12-03'),
                  ('2026-12-10','2026-12-16'),('2026-11-01','2026-12-02'),
                  ('2026-12-02','2026-11-26')]
        for starts,ends in variants:
            with self.subTest(period=(starts,ends)),tempfile.TemporaryDirectory() as d:
                root=Path(d)
                c.persist(self.batch([self.row()],starts,ends),root)
                packet=self.packet(root,[self.row(amount='2.49')])
                self.assertEqual(packet['comparison_status'],'initial_candidate_baseline')
                self.assertEqual(packet['prior_candidate_paths'],[])

    def test_unmatched_rows_can_be_compared_without_inventing_removed_items(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            first,_=c.persist(self.batch([self.row(),self.row('Example apples','4.99')]),root)
            second,_=c.persist(self.batch([self.row(),self.row('Example beans','3.99')]),root)
            packet=self.packet(root,[self.row('Example apples','3.99'),self.row('Example beans','2.99'),self.row('New item','1.99')])
            self.assertEqual(packet['matched_rows'],2)
            self.assertEqual({r['name']:r['prior_candidate_paths'] for r in packet['candidate_price_changes']},
                             {'example apples':[str(first.relative_to(root))],'example beans':[str(second.relative_to(root))]})
            self.assert_non_authorizing(packet)

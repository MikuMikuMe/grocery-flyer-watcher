"""Offline acquisition-health tests; injected runners never perform a network call."""
import copy
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from grocery_flyer_watch import collection_health as h
from grocery_flyer_watch import external_collect as c


NOW = datetime(2026, 12, 1, 7, 4, tzinfo=timezone.utc)
COMMIT = "a" * 40
EDITION = {"starts_on": "2026-11-26", "ends_on": "2026-12-02"}


def records(root, changed=True):
    archive = {
        "url": "https://flyers.smartcanucks.ca/synthetic-test-edition",
        "page_one_url": "https://flyers.smartcanucks.ca/synthetic-test-image.jpg",
        "page_one_sha256": "b" * 64,
    }
    source = {"format": "external-source-evidence-v1", "retailer_id": c.PILOT,
              "edition": EDITION, "archive": archive, "market_verified": False,
              "coverage_complete": False, "gmail_authorized": False}
    candidate = {"format": "external-candidate-batch-v1", "retailer_id": c.PILOT,
                 "edition": EDITION, "archive": archive,
                 "offers": [{"name": "Synthetic fixture oranges", "description": "3 lb",
                             "price_text": "$2.99 each", "price_field_cad": "2.99"}],
                 **dict.fromkeys(h.AUTHORITY, False)}
    source_path, _ = c.persist(source, root)
    candidate_path, _ = c.persist(candidate, root)
    packet = {"format": "external-review-packet-v1", "retailer_id": c.PILOT,
              "edition": EDITION, "candidate_path": candidate_path.relative_to(root).as_posix(),
              "candidate_sha256": candidate_path.stem, "candidate_rows": 1,
              **dict.fromkeys(h.AUTHORITY, False)}
    packet_path, _ = c.persist(packet, root)
    events = [
        {"status": "source_evidence_ready", "path": str(source_path), "new": changed,
         "coverage_complete": False, "gmail_authorized": False},
        {"status": "candidate_ready", "path": str(candidate_path), "new": changed,
         "offers": 1, "gmail_authorized": False},
        {"status": "review_packet_ready", "path": str(packet_path), "new": changed,
         "gmail_authorized": False},
    ]
    return events


def stdout(events):
    return "\n".join(json.dumps(event) for event in events) + "\n"


def runner_for(events, returncode=0):
    def run(command, **kwargs):
        if command[1:3] != ["-m", "grocery_flyer_watch.external_collect"]:
            raise AssertionError("Only the fixed production collector may be run")
        if kwargs.get("check") is not False or kwargs.get("timeout") != 360:
            raise AssertionError("Collector must be bounded and exit status inspected")
        return subprocess.CompletedProcess(command, returncode, stdout(events), "")
    return run


def collect(root, events, *, run_id="100", moment=NOW, returncode=0):
    times = iter([moment, moment + timedelta(seconds=2)])
    return h.collect(root, run_id, 1, "schedule", COMMIT,
                     runner=runner_for(events, returncode), clock=lambda: next(times))


def page_records(root, *, complete, run=100, when=None):
    from test_source_artifacts import acquire, image, URL, URLS, START
    path, manifest = acquire(root, root / f"bundle-{run}", run=run, when=when or START,
                             limit=None if complete else 4)
    events = records(root)
    source = json.loads(Path(events[0]['path']).read_bytes())
    source['archive'] = {'url': URL, 'page_one_url': URLS[1],
                         'page_one_sha256': hashlib.sha256(image(1)).hexdigest()}
    source['original_pages'] = {'manifest_path': path.relative_to(root).as_posix(),
                                'manifest_sha256': path.stem}
    events[0]['path'] = str(c.persist(source, root)[0])
    candidate = json.loads(Path(events[1]['path']).read_bytes())
    candidate['archive'] = source['archive']
    candidate_path = c.persist(candidate, root)[0]
    events[1]['path'] = str(candidate_path)
    packet = json.loads(Path(events[2]['path']).read_bytes())
    packet.update(candidate_path=candidate_path.relative_to(root).as_posix(),
                  candidate_sha256=candidate_path.stem)
    events[2]['path'] = str(c.persist(packet, root)[0])
    return events, manifest


class CollectionHealthTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def test_success_requires_verified_records_and_preserves_no_authority(self):
        events = records(self.root)
        events.insert(1, {"status": "syndicated_blocked", "code": "HTTP_404",
                          "fallback": "weeklyflyer_featured_grid"})
        receipt, path, code = collect(self.root, events)
        self.assertEqual(code, 0)
        self.assertEqual(receipt["outcome"], "success_changed")
        self.assertEqual(receipt["fallback_codes"], ["HTTP_404"])
        self.assertEqual(receipt["candidate"]["rows"], 1)
        self.assertEqual(path.stem, hashlib.sha256(path.read_bytes()).hexdigest())
        self.assertEqual(h.read_receipt(path), receipt)
        self.assertEqual(receipt["repository_persistence"], "not_confirmed_by_acquisition")
        for flag in h.AUTHORITY:
            self.assertIs(receipt[flag], False)

    def test_unchanged_acquisition_gets_new_heartbeat_without_rewriting_candidates(self):
        first_events = records(self.root)
        first, _, code = collect(self.root, first_events)
        candidate_path = self.root / first["candidate"]["path"]
        original_bytes = candidate_path.read_bytes()
        original_stat = candidate_path.stat().st_mtime_ns
        second_events = records(self.root, changed=False)
        second, _, code = collect(self.root, second_events, run_id="101", moment=NOW + timedelta(hours=1))
        self.assertEqual(code, 0)
        self.assertEqual(second["outcome"], "success_no_change")
        self.assertEqual(len(h.health_records(self.root)), 2)
        self.assertEqual(candidate_path.read_bytes(), original_bytes)
        self.assertEqual(candidate_path.stat().st_mtime_ns, original_stat)
        assessment = h.assess(self.root, NOW + timedelta(hours=2))
        self.assertEqual(assessment["last_successful_acquisition_at"], second["acquisition_finished_at"])
        self.assertTrue(assessment["collection_healthy"])
        self.assertEqual(assessment["reviewer_progress"], "not_assessed")

    def test_nonzero_exit_is_failure_even_with_all_records(self):
        receipt, _, code = collect(self.root, records(self.root), returncode=7)
        self.assertEqual(code, 7)
        self.assertEqual(receipt["collector_exit_code"], 7)
        self.assertEqual(receipt["outcome"], "failed")
        self.assertEqual(receipt["failure_code"], "collector_nonzero_exit")

    def test_partial_source_success_does_not_make_collection_successful(self):
        events = records(self.root)[:1]
        events.append({"status": "blocked", "code": "HTTP_403", "gmail_authorized": False})
        receipt, _, code = collect(self.root, events, returncode=2)
        self.assertEqual(code, 2)
        self.assertEqual(receipt["failure_code"], "HTTP_403")
        self.assertIsNotNone(receipt["source_evidence"])
        self.assertIsNone(receipt["candidate"])
        self.assertEqual(h.assess(self.root, NOW + timedelta(minutes=1))["freshness"], "missing")

    def test_failed_candidate_preserves_verified_complete_source_component(self):
        from test_source_artifacts import START
        events, manifest = page_records(self.root, complete=True)
        receipt, _, code = collect(self.root, events[:1] + [
            {"status": "blocked", "code": "grid_edition_mismatch", "gmail_authorized": False}],
            moment=START, returncode=2)
        self.assertEqual(code, 2)
        original_bytes = h.canonical(receipt)
        assessment = h.assess(self.root, START + timedelta(minutes=1))
        original = assessment["components"]["original_source"]
        self.assertEqual(original["status"], "complete")
        self.assertEqual(original["freshness"], "fresh")
        self.assertEqual(original["edition_status"], "current")
        self.assertEqual(original["page_count"], 19)
        self.assertEqual(original["acquired_at"], h.iso(START))
        self.assertEqual(original["age_seconds"], 60)
        self.assertEqual(original["artifact_verification"], "independent_download_required")
        self.assertEqual(assessment["components"]["candidate_enrichment"]["status"], "blocked")
        self.assertEqual(assessment["components"]["review_packet"]["status"], "not_produced")
        self.assertTrue(assessment["candidate_only_failure"])
        self.assertEqual(assessment["freshness"], "missing")
        self.assertIsNone(assessment["last_successful_acquisition_at"])
        self.assertFalse(assessment["collection_healthy"])
        self.assertEqual(h.canonical(receipt), original_bytes)
        for flag in h.AUTHORITY:
            self.assertIs(assessment[flag], False)

    def test_old_partial_bundle_cannot_suppress_source_recovery(self):
        from test_source_artifacts import START
        events, _ = page_records(self.root, complete=False)
        collect(self.root, events[:1] + [{"status": "blocked", "code": "grid_edition_mismatch"}],
                moment=START, returncode=2)
        assessment = h.assess(self.root, START + timedelta(minutes=1))
        self.assertEqual(assessment["components"]["original_source"]["status"], "missing")
        self.assertFalse(assessment["candidate_only_failure"])

    def test_stale_or_expired_original_source_does_not_suppress_recovery(self):
        from test_source_artifacts import START
        events, _ = page_records(self.root, complete=True)
        collect(self.root, events[:1] + [{"status": "blocked", "code": "grid_edition_mismatch"}],
                moment=START, returncode=2)
        stale = h.assess(self.root, START + timedelta(hours=3))
        self.assertEqual(stale["components"]["original_source"]["freshness"], "stale")
        self.assertFalse(stale["candidate_only_failure"])
        # Freshness and local edition validity are separate. The old edition is
        # expired after Kingston midnight even under a generous health threshold.
        expired = h.assess(self.root, datetime(2026, 12, 3, 5, 1, tzinfo=timezone.utc),
                           max_age_seconds=86400)
        self.assertEqual(expired["components"]["original_source"]["freshness"], "fresh")
        self.assertEqual(expired["components"]["original_source"]["edition_status"], "expired")
        self.assertFalse(expired["candidate_only_failure"])

    def test_failed_source_references_are_verified_and_missing_manifest_blocks(self):
        from test_source_artifacts import START
        events, manifest = page_records(self.root, complete=True)
        receipt, _, _ = collect(self.root, events[:1] + [{"status": "blocked", "code": "grid_edition_mismatch"}],
                                 moment=START, returncode=2)
        source = json.loads((self.root / receipt["source_evidence"]["path"]).read_bytes())
        (self.root / source["original_pages"]["manifest_path"]).unlink()
        with self.assertRaisesRegex(h.HealthError, "invalid_source_handoff"):
            h.assess(self.root, START + timedelta(minutes=1))

    def test_failed_source_cannot_replay_another_runs_complete_bundle(self):
        from test_source_artifacts import START
        events, _ = page_records(self.root, complete=True)
        receipt, _, _ = collect(self.root, events[:1] + [{"status": "blocked", "code": "grid_edition_mismatch"}],
                                 moment=START, returncode=2)
        replay = copy.deepcopy(receipt)
        replay["run_id"] = "101"
        h.persist_receipt(self.root, replay)
        with self.assertRaisesRegex(h.HealthError, "run_mismatch"):
            h.assess(self.root, START + timedelta(minutes=1))

    def test_candidate_source_observation_is_bounded_public_and_time_bound(self):
        observation = {"source_id": "weeklyflyer_featured_grid", "url": c.GRID,
                       "sha256": "a" * 64, "observed_at": h.iso(NOW),
                       "expected_edition": EDITION,
                       "sections": [{"heading_sha256": "c" * 64, "date_status": "parsed",
                                     "edition": {"starts_on": "2026-12-03", "ends_on": "2026-12-09"}}]}
        self.assertEqual(h.candidate_source_observation(observation, EDITION, (NOW, NOW)), observation)
        for mutation in ({"raw_heading": "private@example.invalid"}, {"url": "https://example.invalid"},
                         {"sections": observation["sections"] * 17},
                         {"expected_edition": {"starts_on": "2026-12-03", "ends_on": "2026-12-09"}},
                         {"observed_at": h.iso(NOW - timedelta(seconds=1))}):
            with self.subTest(mutation=mutation), self.assertRaises(h.HealthError):
                h.candidate_source_observation(dict(observation, **mutation), EDITION, (NOW, NOW))
        events = records(self.root)[:1]
        source = json.loads(Path(events[0]["path"]).read_bytes())
        source["candidate_source_observation"] = observation
        events[0]["path"] = str(c.persist(source, self.root)[0])
        collect(self.root, events + [{"status": "blocked", "code": "grid_edition_mismatch"}], returncode=2)
        assessment = h.assess(self.root, NOW + timedelta(minutes=1))
        self.assertEqual(assessment["components"]["candidate_enrichment"]["source_observation"], observation)

    def test_zero_exit_with_missing_events_fails_and_leaves_health_evidence(self):
        receipt, path, code = collect(self.root, records(self.root)[:1])
        self.assertEqual(code, 2)
        self.assertEqual(receipt["collector_exit_code"], 0)
        self.assertEqual(receipt["failure_code"], "missing_success_proof")
        self.assertTrue(path.exists())

    def test_tampered_candidate_does_not_refresh_success_timestamp(self):
        events = records(self.root)
        Path(events[1]["path"]).write_text("{}")
        receipt, _, code = collect(self.root, events)
        self.assertEqual(code, 2)
        self.assertEqual(receipt["failure_code"], "record_digest_mismatch")

    def test_escaping_paths_and_unexpected_authority_fail(self):
        for field, value in (("path", "../outside.json"), ("gmail_authorized", True)):
            with self.subTest(field=field):
                events = records(self.root)
                events[1][field] = value
                with self.assertRaises(h.HealthError):
                    h.inspect_output(self.root, stdout(events), 0)

    def test_symlinked_record_is_rejected(self):
        events = records(self.root)
        path = Path(events[1]["path"])
        moved = path.with_suffix(".saved")
        path.rename(moved)
        path.symlink_to(moved)
        with self.assertRaisesRegex(h.HealthError, "symlink"):
            h.inspect_output(self.root, stdout(events), 0)

    def test_event_order_duplicate_and_blocked_success_are_rejected(self):
        events = records(self.root)
        variants = [list(reversed(events)), events + [events[1]],
                    events + [{"status": "blocked", "code": "HTTP_403"}]]
        for broken in variants:
            with self.subTest(events=broken):
                with self.assertRaises(h.HealthError):
                    h.inspect_output(self.root, stdout(broken), 0)

    def test_packet_must_reference_the_verified_candidate(self):
        events = records(self.root)
        path = Path(events[2]["path"])
        packet = json.loads(path.read_bytes())
        packet["candidate_sha256"] = "f" * 64
        replacement, _ = c.persist(packet, self.root)
        events[2]["path"] = str(replacement)
        with self.assertRaisesRegex(h.HealthError, "packet_candidate_mismatch"):
            h.inspect_output(self.root, stdout(events), 0)

    def test_timeout_records_failure_without_exposing_process_output(self):
        def timeout(*args, **kwargs):
            raise subprocess.TimeoutExpired("fixed collector", 360, output="PRIVATE TEST TEXT")
        receipt, _, code = h.collect(self.root, "100", 1, "schedule", COMMIT,
                                      runner=timeout, clock=lambda: NOW)
        self.assertEqual(code, 124)
        self.assertEqual(receipt["failure_code"], "collector_timeout")
        self.assertNotIn("PRIVATE TEST TEXT", json.dumps(receipt))

    def test_missing_stale_and_failed_are_separate(self):
        missing = h.assess(self.root, NOW)
        self.assertEqual(missing["freshness"], "missing")
        self.assertIsNone(missing["latest_outcome"])
        collect(self.root, records(self.root))
        failed, _, _ = collect(self.root, [{"status": "blocked", "code": "HTTP_403"}],
                                run_id="101", moment=NOW + timedelta(minutes=30), returncode=2)
        current = h.assess(self.root, NOW + timedelta(hours=1))
        self.assertEqual(current["freshness"], "fresh")
        self.assertEqual(current["latest_outcome"], "failed")
        self.assertFalse(current["collection_healthy"])
        self.assertEqual(current["latest_failure_code"], failed["failure_code"])
        self.assertEqual(h.assess(self.root, NOW + timedelta(hours=3))["freshness"], "stale")

    def test_future_timestamps_more_than_five_minutes_are_rejected(self):
        receipt, _, _ = collect(self.root, records(self.root), moment=NOW + timedelta(minutes=10))
        with self.assertRaisesRegex(h.HealthError, "future_acquisition_timestamp"):
            h.assess(self.root, NOW)
        h.validate_receipt(receipt, NOW + timedelta(minutes=6))

    def test_no_unknown_private_fields_or_inconsistent_success(self):
        receipt, _, _ = collect(self.root, records(self.root))
        for changed in (dict(receipt, reviewer_checkpoint=36), dict(receipt, gmail_authorized=True),
                        dict(receipt, repository_persistence="pushed"),
                        dict(receipt, outcome="success_no_change"),
                        dict(receipt, acquisition_finished_at="2026-11-30T00:00:00Z")):
            with self.subTest(changed=changed):
                with self.assertRaises(h.HealthError):
                    h.validate_receipt(changed)

    def test_same_run_attempt_conflicts_fail_but_exact_retry_is_idempotent(self):
        receipt, path, _ = collect(self.root, records(self.root))
        self.assertEqual(h.persist_receipt(self.root, receipt), path)
        conflicting = copy.deepcopy(receipt)
        conflicting["acquisition_finished_at"] = h.iso(NOW + timedelta(seconds=3))
        with self.assertRaisesRegex(h.HealthError, "conflicting_run_receipts"):
            h.persist_receipt(self.root, conflicting)

    def test_tampered_health_is_not_silently_ignored(self):
        _, path, _ = collect(self.root, records(self.root))
        path.write_text("{}")
        with self.assertRaisesRegex(h.HealthError, "health_digest_mismatch"):
            h.assess(self.root, NOW + timedelta(minutes=1))

    def test_saved_success_with_missing_candidate_is_not_healthy(self):
        receipt, _, _ = collect(self.root, records(self.root))
        (self.root / receipt["candidate"]["path"]).unlink()
        with self.assertRaisesRegex(h.HealthError, "record_unavailable"):
            h.assess(self.root, NOW + timedelta(minutes=1))

    def test_health_write_cannot_follow_an_empty_directory_symlink(self):
        with tempfile.TemporaryDirectory() as outside:
            directory = self.root / "data" / "external-health" / c.PILOT
            directory.parent.mkdir(parents=True)
            directory.symlink_to(outside, target_is_directory=True)
            with self.assertRaisesRegex(h.HealthError, "symlink"):
                collect(self.root, records(self.root))
            self.assertEqual(list(Path(outside).iterdir()), [])

    def test_required_source_handoff_flag_is_forwarded_and_legacy_proof_is_insufficient(self):
        events = records(self.root)
        commands = []
        def run(command, **kwargs):
            commands.append(command)
            return runner_for(events)(command, **kwargs)
        receipt, _, code = h.collect(self.root, "100", 1, "schedule", COMMIT,
                                      runner=run, clock=lambda: NOW, require_source_artifacts=True)
        self.assertIn("--require-source-artifacts", commands[0])
        self.assertEqual(code, 2)
        self.assertEqual(receipt["failure_code"], "missing_source_handoff")

    def test_production_requires_complete_edition_and_preserves_legacy_history(self):
        from test_source_artifacts import START
        events, _ = page_records(self.root, complete=False)
        receipt, _, code = h.collect(self.root, '100', 1, 'schedule', COMMIT,
                                     runner=runner_for(events), clock=lambda: START,
                                     require_source_artifacts=True)
        self.assertEqual(code, 2)
        self.assertEqual(receipt['failure_code'], 'incomplete_source_handoff')
        self.assertFalse(h.assess(self.root, START)['collection_healthy'])
        # Old genuine source manifests and saved heartbeat history are readable.
        self.assertIsNotNone(h.inspect_output(self.root, stdout(events), 0)['source_evidence'])

    def test_complete_edition_health_binds_actual_run_and_acquisition_window(self):
        from test_source_artifacts import START
        events, manifest = page_records(self.root, complete=True)
        times = iter([START, START + timedelta(seconds=2)])
        receipt, _, code = h.collect(self.root, '100', 1, 'workflow_dispatch', COMMIT,
                                     runner=runner_for(events), clock=lambda: next(times),
                                     require_source_artifacts=True)
        self.assertEqual(code, 0)
        self.assertEqual(len(manifest['bundle']['pages']), 19)
        self.assertTrue(h.assess(self.root, START+timedelta(minutes=1))['collection_healthy'])
        for identity, interval, failure in [
                (('101', 1), (START, START+timedelta(seconds=2)), 'run_mismatch'),
                (('100', 2), (START, START+timedelta(seconds=2)), 'run_mismatch'),
                (('100', 1), (START+timedelta(hours=2), START+timedelta(hours=2, seconds=2)), 'time_mismatch')]:
            with self.subTest(failure=failure, identity=identity), self.assertRaisesRegex(h.HealthError, failure):
                h.inspect_output(self.root, stdout(events), 0, require_source_artifacts=True,
                                 run_identity=identity, acquisition_interval=interval)
        standalone = subprocess.run([sys.executable, '-I', h.__file__, 'assess', '--root', str(self.root),
                                     '--now', h.iso(START+timedelta(minutes=1))],
                                    capture_output=True, text=True, check=False)
        self.assertEqual(standalone.returncode, 0, standalone.stdout+standalone.stderr)
        self.assertTrue(json.loads(standalone.stdout)['collection_healthy'])
        self.assertTrue(all(receipt[key] is False for key in h.AUTHORITY))

    def test_page_failure_cannot_refresh_an_earlier_success(self):
        from test_source_artifacts import START
        events, _ = page_records(self.root, complete=True)
        collect(self.root, events, moment=START)
        failed, _, code = collect(self.root, [{'status': 'blocked', 'code': 'edition_byte_budget_exceeded'}],
                                  run_id='101', moment=START+timedelta(hours=2), returncode=2)
        self.assertEqual(code, 2)
        self.assertEqual(failed['outcome'], 'failed')
        status = h.assess(self.root, START+timedelta(hours=2, minutes=1))
        self.assertFalse(status['collection_healthy'])
        self.assertEqual(status['last_successful_acquisition_at'], h.iso(START+timedelta(seconds=2)))
        self.assertEqual(status['latest_failure_code'], 'edition_byte_budget_exceeded')

    def test_real_manifest_is_bound_to_the_source_and_standalone_assessor_loads_it(self):
        from test_source_artifacts import acquire, image, URL, URLS, START
        path, manifest = acquire(self.root, self.root / "bundle")
        events = records(self.root)
        source_path = Path(events[0]["path"])
        source = json.loads(source_path.read_bytes())
        source["archive"] = {"url": URL, "page_one_url": URLS[1],
                             "page_one_sha256": hashlib.sha256(image(1)).hexdigest()}
        source["original_pages"] = {"manifest_path": path.relative_to(self.root).as_posix(),
                                    "manifest_sha256": path.stem}
        source_path, _ = c.persist(source, self.root)
        events[0]["path"] = str(source_path)
        candidate = json.loads(Path(events[1]["path"]).read_bytes())
        candidate["archive"] = source["archive"]
        candidate_path, _ = c.persist(candidate, self.root)
        events[1]["path"] = str(candidate_path)
        packet = json.loads(Path(events[2]["path"]).read_bytes())
        packet.update(candidate_path=candidate_path.relative_to(self.root).as_posix(),
                      candidate_sha256=candidate_path.stem)
        packet_path, _ = c.persist(packet, self.root)
        events[2]["path"] = str(packet_path)
        receipt, _, code = collect(self.root, events, moment=START)
        self.assertEqual(code, 0)
        standalone = subprocess.run([sys.executable, '-I', h.__file__, "assess", "--root", str(self.root),
                                     "--now", h.iso(START + timedelta(minutes=1))],
                                    capture_output=True, text=True, check=False)
        self.assertEqual(standalone.returncode, 0, standalone.stdout + standalone.stderr)
        self.assertTrue(json.loads(standalone.stdout)["collection_healthy"])
        changed = copy.deepcopy(source)
        changed["archive"]["page_one_sha256"] = "f" * 64
        changed_path, _ = c.persist(changed, self.root)
        events[0]["path"] = str(changed_path)
        with self.assertRaisesRegex(h.HealthError, "fingerprint_mismatch"):
            h.inspect_output(self.root, stdout(events), 0)


if __name__ == "__main__":
    unittest.main()

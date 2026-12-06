"""Offline recovery decisions; no dispatch, provider write or mail occurs here."""
import copy
from datetime import timedelta
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from grocery_flyer_watch import collection_health as h
from grocery_flyer_watch import collection_recovery as r
from test_collection_health import COMMIT, NOW, collect, records, page_records


CHECK = NOW + timedelta(hours=5)


def workflow_run(run_id="100", *, created=NOW, event="schedule", status="completed",
                 conclusion="success", title="External flyer collection pilot", branch="main"):
    return {"id": int(run_id), "path": r.WORKFLOW_PATH, "head_branch": branch,
            "head_sha": COMMIT, "event": event, "status": status, "run_attempt": 1,
            "conclusion": conclusion if status == "completed" else None,
            "created_at": h.iso(created), "updated_at": h.iso(created + timedelta(seconds=10)),
            "display_title": title,
            "repository": {"full_name": r.REPOSITORY, "id": r.REPOSITORY_ID}}


def observation(runs=None, *, now=CHECK, total=None):
    runs = [workflow_run()] if runs is None else runs
    return {"format": "github-collection-runs-observation-v1", "observed_at": h.iso(now),
            "requests": [{"url": r.RUNS_URL + "?per_page=100&page=1", "response": {
                "total_count": len(runs) if total is None else total, "workflow_runs": runs}}]}


def private_history(files=None, *, now=CHECK):
    return {"format": "private-collection-recovery-history-v1", "observed_at": h.iso(now),
            "directory_id": "synthetic-private-directory", "listing_complete": True,
            "evidence_ref": "synthetic fresh complete provider listing",
            "files": [] if files is None else files}


class CollectionRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        base = Path(self.temp.name)
        self.root = base / "repo"
        self.root.mkdir()
        self.attempts = base / "actual-provider-materialization"
        self.attempts.mkdir()
        self.originals = base / "originals"
        self.saved_health, _, _ = collect(self.root, records(self.root))
        self.history = private_history()

    def plan(self, *, runs=None, now=CHECK, history=None):
        return r.plan(self.root, now, runs or observation(now=now), self.attempts,
                      history or self.history)

    def materialize(self, record):
        """Synthetic provider fixture: independently written bytes and real test xattrs."""
        original = r.save_private(record, self.originals)
        target = self.attempts / original.name
        target.write_bytes(original.read_bytes())
        file_id = "libfile_synthetic_" + str(len(self.history["files"]))
        os.setxattr(target, "user.library-file-id", file_id.encode())
        os.setxattr(target, "user.library-file-version", b"0")
        self.history["files"].append({"name": target.name, "library_file_id": file_id,
                                      "library_version_id": None})
        return original, target

    def intent(self, *, moment=CHECK):
        return self.plan(now=moment, history=private_history(now=moment))["intent"]

    def test_stale_acquisition_proposes_one_exact_existing_workflow(self):
        result = self.plan()
        self.assertEqual(result["action"], "persist_intent_then_dispatch_once")
        self.assertEqual(result["collection_health"]["freshness"], "stale")
        self.assertEqual(result["dispatch"]["workflow_id"], "external-collection.yml")
        self.assertEqual(result["dispatch"]["ref"], "main")
        self.assertEqual(len(result["dispatch"]["inputs"]["recovery_key"]), 32)
        self.assertFalse(result["durable_saved"])
        for flag in h.AUTHORITY:
            self.assertIs(result[flag], False)
            self.assertIs(result["intent"][flag], False)
        self.assertNotIn("libfile", json.dumps(result["intent"]))

    def test_fresh_collection_does_not_dispatch(self):
        collect(self.root, records(self.root, changed=False), run_id="101", moment=CHECK - timedelta(minutes=5))
        result = self.plan()
        self.assertEqual(result["reason"], "collection_healthy")
        self.assertIsNone(result["dispatch"])

    def test_latest_failure_after_fresh_success_can_need_recovery(self):
        collect(self.root, records(self.root), run_id="101", moment=CHECK - timedelta(minutes=30))
        collect(self.root, [{"status": "blocked", "code": "HTTP_403"}], run_id="102",
                moment=CHECK - timedelta(minutes=10), returncode=2)
        result = self.plan()
        self.assertEqual(result["action"], "persist_intent_then_dispatch_once")
        self.assertEqual(result["collection_health"]["freshness"], "fresh")
        self.assertFalse(result["collection_health"]["collection_healthy"])

    def candidate_failure(self, *, moment=CHECK - timedelta(minutes=1), run_id="101"):
        events, _ = page_records(self.root, complete=True, run=int(run_id), when=moment)
        return collect(self.root, events[:1] + [
            {"status": "blocked", "code": "grid_edition_mismatch", "gmail_authorized": False}],
            run_id=run_id, moment=moment, returncode=2)

    def test_fresh_original_edition_avoids_pointless_candidate_failure_refetch(self):
        self.candidate_failure()
        result = self.plan()
        self.assertEqual(result["action"], "none")
        self.assertEqual(result["reason"], "fresh_original_source_candidate_blocked")
        self.assertTrue(result["requires_operator_attention"])
        self.assertIsNone(result["dispatch"])
        self.assertIsNone(result["intent"])
        self.assertFalse(result["collection_health"]["collection_healthy"])
        self.assertEqual(result["collection_health"]["components"]["original_source"]["freshness"], "fresh")

    def test_candidate_suppression_needs_fresh_current_complete_source(self):
        self.candidate_failure(moment=CHECK - timedelta(hours=3))
        self.assertEqual(self.plan()["action"], "persist_intent_then_dispatch_once")

    def test_candidate_failure_cannot_hide_unresolved_intent_or_active_run(self):
        self.materialize(self.intent())
        self.candidate_failure(moment=CHECK, run_id="101")
        later = CHECK + timedelta(seconds=30)
        self.history["observed_at"] = h.iso(later)
        result = self.plan(now=later, runs=observation([], now=later))
        self.assertEqual(result["reason"], "unresolved_dispatch_intent")
        self.assertIsNone(result["dispatch"])

    def test_fresh_candidate_failure_still_requires_complete_private_history(self):
        self.candidate_failure()
        history = dict(private_history(), listing_complete=False)
        with self.assertRaisesRegex(r.RecoveryError, "incomplete_attempt_history"):
            self.plan(history=history)

    def test_new_complete_source_can_cancel_only_an_uncalled_prepared_dispatch(self):
        intent = self.intent()
        _, target = self.materialize(intent)
        sha = target.name[:-len(r.SUFFIX)]
        self.candidate_failure(moment=CHECK + timedelta(seconds=10))
        later = CHECK + timedelta(seconds=30)
        self.history["observed_at"] = h.iso(later)
        runs = observation(now=later)
        guard = r.first_dispatch(self.root, later, runs, self.attempts, self.history, sha)
        self.assertEqual(guard["reason"], "fresh_original_source_candidate_blocked")
        self.assertIsNone(guard["dispatch"])
        with self.assertRaisesRegex(r.RecoveryError, "no_dispatch_call"):
            r.cancel_before_dispatch(self.root, later, runs, self.attempts, self.history, sha,
                                      no_dispatch_call_made=False)
        closure = r.cancel_before_dispatch(self.root, later, runs, self.attempts, self.history, sha,
                                           no_dispatch_call_made=True)
        self.assertEqual(closure["action"], "persist_pre_dispatch_cancellation")
        self.assertEqual(closure["cancellation"]["reason"], "fresh_original_source_candidate_blocked")
        self.materialize(closure["cancellation"])
        self.assertEqual(self.plan(now=later, runs=runs)["reason"], "fresh_original_source_candidate_blocked")

    def test_completed_failed_recovery_episode_is_not_reopened_for_candidate_failure(self):
        intent = self.intent(moment=NOW + timedelta(hours=2, minutes=1))
        self.materialize(intent)
        run = workflow_run("102", created=NOW + timedelta(hours=2, minutes=2), event="workflow_dispatch",
                           conclusion="failure", title="Food Basics recovery " + intent["recovery_key"])
        self.candidate_failure()
        result = self.plan(runs=observation([run, workflow_run()]))
        self.assertEqual(result["reason"], "catch_up_already_attempted_for_acquisition")
        self.assertIsNone(result["dispatch"])
        self.assertEqual(len(result["new_reconciliations"]), 1)

    def test_all_active_statuses_suppress_including_old_waiting_other_branch(self):
        for status in r.ACTIVE:
            with self.subTest(status=status):
                runs = observation([workflow_run(status=status, branch="some-other-branch")])
                result = self.plan(runs=runs)
                self.assertEqual(result["reason"], "collector_run_active")
                self.assertIsNone(result["dispatch"])

    def test_failed_manual_attempt_still_rate_limits(self):
        runs = observation([workflow_run(event="workflow_dispatch", conclusion="failure",
                            created=CHECK - timedelta(minutes=45))])
        self.assertEqual(self.plan(runs=runs)["reason"], "recent_manual_attempt_cooldown")

    def test_wrong_workflow_repository_and_unexpected_state_fail_closed(self):
        for field, value in (("status", "unknown"),
                             ("repository", {"full_name": "someone/else", "id": r.REPOSITORY_ID})):
            with self.subTest(field=field):
                run = workflow_run()
                run[field] = value
                with self.assertRaises(r.RecoveryError):
                    self.plan(runs=observation([run]))

    def test_repository_wide_ci_runs_do_not_suppress_or_trigger_recovery(self):
        unrelated = workflow_run("200", created=CHECK, status="in_progress", event="workflow_dispatch")
        unrelated["path"] = ".github/workflows/ci.yml"
        sample = observation([unrelated, workflow_run()])
        self.assertEqual(self.plan(runs=sample)["action"], "persist_intent_then_dispatch_once")
        sample["requests"][0]["url"] = r.WORKFLOW_RUNS_URL + "?per_page=100"
        with self.assertRaisesRegex(r.RecoveryError, "wrong_workflow"):
            self.plan(runs=sample)

    def test_stale_or_future_provider_observation_blocks(self):
        for delta in (timedelta(minutes=-6), timedelta(minutes=2)):
            with self.subTest(delta=delta):
                with self.assertRaisesRegex(r.RecoveryError, "stale_or_future"):
                    self.plan(runs=observation(now=CHECK + delta))

    def test_partial_recent_page_cannot_hide_older_active_run(self):
        first = [workflow_run(str(200 - i), created=CHECK - timedelta(minutes=3 * (i + 1)))
                 for i in range(100)]
        sample = observation(first, total=101)
        with self.assertRaisesRegex(r.RecoveryError, "incomplete_active"):
            self.plan(runs=sample)
        for status in sorted(r.ACTIVE):
            sample["requests"].append({"url": r.RUNS_URL + "?per_page=100&status=" + status,
                "response": {"total_count": 0, "workflow_runs": []}})
        self.assertEqual(self.plan(runs=sample)["action"], "persist_intent_then_dispatch_once")
        waiting = next(item for item in sample["requests"] if "status=waiting" in item["url"])
        waiting["response"] = {"total_count": 1, "workflow_runs": [workflow_run("50", status="waiting") ]}
        self.assertEqual(self.plan(runs=sample)["reason"], "collector_run_active")

    def test_truncated_recent_window_and_filtered_history_are_rejected(self):
        first = [workflow_run(str(200 - i), created=CHECK - timedelta(seconds=20 + i)) for i in range(100)]
        with self.assertRaisesRegex(r.RecoveryError, "incomplete_recent"):
            self.plan(runs=observation(first, total=101))
        sample = observation()
        sample["requests"][0]["url"] += "&event=schedule"
        with self.assertRaisesRegex(r.RecoveryError, "unsupported_workflow_filter"):
            self.plan(runs=sample)

    def test_complete_multiple_pages_are_supported(self):
        sample = observation()
        sample["requests"] = [
            {"url": r.RUNS_URL + "?per_page=1&page=1", "response": {
                "total_count": 2, "workflow_runs": [workflow_run("101", created=NOW + timedelta(hours=1))]}},
            {"url": r.RUNS_URL + "?per_page=1&page=2", "response": {
                "total_count": 2, "workflow_runs": [workflow_run()]}}]
        self.assertEqual(self.plan(runs=sample)["action"], "persist_intent_then_dispatch_once")
        sample["requests"][1]["response"]["total_count"] = 3
        with self.assertRaisesRegex(r.RecoveryError, "inconsistent_workflow_pages"):
            self.plan(runs=sample)

    def test_empty_private_history_requires_fresh_complete_listing_evidence(self):
        for changed in ({"listing_complete": False}, {"evidence_ref": ""},
                        {"observed_at": h.iso(CHECK - timedelta(minutes=6))}):
            with self.subTest(changed=changed):
                history = dict(private_history(), **changed)
                with self.assertRaises(r.RecoveryError):
                    self.plan(history=history)

    def test_verified_later_scheduled_acquisition_fences_old_uncertainty(self):
        old = self.intent()
        _, target = self.materialize(old)
        old_sha = target.name[:-len(r.SUFFIX)]
        moment = CHECK + timedelta(minutes=10)
        collect(self.root, records(self.root), run_id="201", moment=moment)
        later = moment + timedelta(hours=3)
        self.history["observed_at"] = h.iso(later)
        successful = workflow_run("201", created=moment)
        result = self.plan(now=later, runs=observation([successful], now=later))
        self.assertEqual(result["action"], "persist_intent_then_dispatch_once")
        self.assertEqual(result["historical_unresolved_intents"][0]["intent_sha256"], old_sha)
        self.assertTrue(result["requires_operator_attention"])
        self.assertFalse(result["new_reconciliations"])
        self.assertNotEqual(result["intent"]["recovery_key"], old["recovery_key"])
        _, current = self.materialize(result["intent"])
        current_sha = current.name[:-len(r.SUFFIX)]
        guard_time = later + timedelta(seconds=10)
        self.history["observed_at"] = h.iso(guard_time)
        guard = r.first_dispatch(self.root, guard_time, observation([successful], now=guard_time),
                                 self.attempts, self.history, current_sha)
        self.assertEqual(guard["action"], "dispatch_once")
        self.assertEqual(guard["historical_unresolved_intents"][0]["intent_sha256"], old_sha)
        self.assertIsNone(r.first_dispatch(self.root, guard_time,
                          observation([successful], now=guard_time), self.attempts,
                          self.history, old_sha)["dispatch"])

    def test_later_receipt_without_matching_scheduled_provider_success_does_not_fence(self):
        self.materialize(self.intent())
        moment = CHECK + timedelta(minutes=10)
        collect(self.root, records(self.root), run_id="201", moment=moment)
        later = moment + timedelta(hours=3)
        self.history["observed_at"] = h.iso(later)
        for runs in ([], [workflow_run("201", created=moment, conclusion="failure")],
                     [workflow_run("201", created=moment, event="workflow_dispatch")],
                     [workflow_run("202", created=moment)],
                     [dict(workflow_run("201", created=moment), run_attempt=2)],
                     [dict(workflow_run("201", created=moment), run_attempt=None)]):
            with self.subTest(runs=runs):
                result = self.plan(now=later, runs=observation(runs, now=later))
                self.assertEqual(result["reason"], "unresolved_dispatch_intent")
                self.assertIsNone(result["dispatch"])

    def test_verified_boundary_survives_a_newer_non_schedule_acquisition(self):
        self.materialize(self.intent())
        moment = CHECK + timedelta(minutes=10)
        collect(self.root, records(self.root), run_id="201", moment=moment)
        # A later acquisition can update freshness without itself being proof
        # of restored scheduled cadence or of the old uncertain call outcome.
        newer = moment + timedelta(minutes=30)
        times = iter([newer, newer + timedelta(seconds=2)])
        from test_collection_health import runner_for
        h.collect(self.root, "202", 1, "push", COMMIT,
                  runner=runner_for(records(self.root)), clock=lambda: next(times))
        later = newer + timedelta(hours=3)
        self.history["observed_at"] = h.iso(later)
        runs = observation([workflow_run("202", created=newer, event="push"),
                            workflow_run("201", created=moment)], now=later)
        result = self.plan(now=later, runs=runs)
        self.assertEqual(result["action"], "persist_intent_then_dispatch_once")
        proof = result["historical_unresolved_intents"][0]["later_scheduled_acquisition"]
        self.assertEqual(proof["run_id"], "201")
        self.assertEqual(proof["current_episode_acquisition_at"], h.iso(newer+timedelta(seconds=2)))

    def test_verified_new_episode_does_not_bypass_active_or_cooldown(self):
        self.materialize(self.intent())
        moment = CHECK + timedelta(minutes=10)
        collect(self.root, records(self.root), run_id="201", moment=moment)
        later = moment + timedelta(hours=3)
        self.history["observed_at"] = h.iso(later)
        successful = workflow_run("201", created=moment)
        for run, reason in (
            (workflow_run("202", created=later-timedelta(minutes=1), status="queued"), "collector_run_active"),
            (workflow_run("203", created=later-timedelta(minutes=5), event="workflow_dispatch"), "recent_manual_attempt_cooldown")):
            result = self.plan(now=later, runs=observation([run,successful], now=later))
            self.assertEqual(result["reason"], reason)
            self.assertIsNone(result["dispatch"])
            self.assertEqual(len(result["historical_unresolved_intents"]), 1)

    def test_saved_unmatched_intent_blocks_even_when_provider_lists_no_runs(self):
        self.materialize(self.intent())
        result = self.plan(runs=observation([]))
        self.assertEqual(result["reason"], "unresolved_dispatch_intent")
        self.assertIsNone(result["dispatch"])
        self.assertTrue(result["requires_operator_attention"])

    def test_real_zero_version_is_accepted_but_missing_metadata_is_not(self):
        _, target = self.materialize(self.intent())
        self.assertEqual(self.plan()["reason"], "unresolved_dispatch_intent")
        os.removexattr(target, "user.library-file-version")
        with self.assertRaisesRegex(r.RecoveryError, "missing_attempt_provider_metadata"):
            self.plan()

    def test_wrong_provider_identity_or_version_is_rejected(self):
        _, target = self.materialize(self.intent())
        os.setxattr(target, "user.library-file-id", b"libfile_wrong")
        with self.assertRaisesRegex(r.RecoveryError, "identity_mismatch"):
            self.plan()
        os.setxattr(target, "user.library-file-id", self.history["files"][0]["library_file_id"].encode())
        self.history["files"][0]["library_version_id"] = "1"
        with self.assertRaisesRegex(r.RecoveryError, "version_mismatch"):
            self.plan()

    def test_noncanonical_version_metadata_is_rejected(self):
        _, target = self.materialize(self.intent())
        for version in ("00", "٠", "-1", "1.0", "", "True"):
            os.setxattr(target, "user.library-file-version", version.encode())
            with self.assertRaises(r.RecoveryError):
                self.plan()

    def test_unlisted_or_missing_private_file_blocks(self):
        _, target = self.materialize(self.intent())
        with self.assertRaisesRegex(r.RecoveryError, "materialization_incomplete"):
            self.plan(history=private_history())
        target.unlink()
        with self.assertRaisesRegex(r.RecoveryError, "materialization_incomplete"):
            self.plan()

    def test_exact_provider_run_resolves_intent_without_authorizing_another_dispatch(self):
        intent = self.intent(moment=NOW + timedelta(hours=2, minutes=1))
        self.materialize(intent)
        run = workflow_run("102", created=NOW + timedelta(hours=2, minutes=2), event="workflow_dispatch",
                           conclusion="failure", title="Food Basics recovery " + intent["recovery_key"])
        result = self.plan(runs=observation([run, workflow_run()]))
        self.assertEqual(result["reason"], "catch_up_already_attempted_for_acquisition")
        self.assertEqual(len(result["new_reconciliations"]), 1)
        self.assertIsNone(result["dispatch"])
        self.assertEqual(result["new_reconciliations"][0]["run"]["id"], "102")

    def test_wrong_branch_or_old_title_cannot_resolve_intent(self):
        intent = self.intent()
        self.materialize(intent)
        for branch, title, moment in (("wrong", "Food Basics recovery " + intent["recovery_key"], CHECK),
                                     ("main", "Unrelated workflow", CHECK),
                                     ("main", "Food Basics recovery " + intent["recovery_key"], NOW)):
            run = workflow_run("102", created=moment, event="workflow_dispatch", title=title, branch=branch)
            self.assertEqual(self.plan(runs=observation([run]))["reason"], "unresolved_dispatch_intent")

    def test_duplicate_provider_dispatches_fail_closed(self):
        intent = self.intent()
        self.materialize(intent)
        runs = [workflow_run(str(i), created=CHECK, event="workflow_dispatch",
                             title="Food Basics recovery " + intent["recovery_key"]) for i in (102, 101)]
        with self.assertRaisesRegex(r.RecoveryError, "duplicate_recovery_dispatches"):
            self.plan(runs=observation(runs))

    def test_saved_reconciliation_preserves_history_after_run_leaves_recent_page(self):
        intent = self.intent(moment=NOW + timedelta(hours=2, minutes=1))
        self.materialize(intent)
        run = workflow_run("102", created=NOW + timedelta(hours=2, minutes=2), event="workflow_dispatch",
                           title="Food Basics recovery " + intent["recovery_key"])
        result = self.plan(runs=observation([run]))
        self.materialize(result["new_reconciliations"][0])
        later = CHECK + timedelta(hours=3)
        collect(self.root, records(self.root, changed=False), run_id="103", moment=CHECK)
        self.history["observed_at"] = h.iso(later)
        result = self.plan(now=later, runs=observation([workflow_run("103", created=CHECK)], now=later))
        self.assertEqual(result["action"], "persist_intent_then_dispatch_once")
        self.assertNotEqual(result["intent"]["recovery_key"], intent["recovery_key"])

    def test_duplicate_intent_for_same_episode_is_rejected(self):
        intent = self.intent()
        self.materialize(intent)
        second = copy.deepcopy(intent)
        second["prepared_at"] = h.iso(CHECK + timedelta(seconds=1))
        self.materialize(second)
        with self.assertRaisesRegex(r.RecoveryError, "duplicate_recovery_intents"):
            self.plan()

    def test_private_records_are_content_addressed_immutable_and_rejected_inside_git(self):
        intent = self.intent()
        path = r.save_private(intent, self.originals)
        self.assertEqual(path.name, hashlib.sha256(path.read_bytes()).hexdigest() + r.SUFFIX)
        self.assertEqual(r.save_private(intent, self.originals), path)
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        (self.root / ".git").mkdir()
        with self.assertRaisesRegex(r.RecoveryError, "git_checkout"):
            r.save_private(intent, self.root / "private")

    def test_malformed_health_cannot_be_used_to_dispatch(self):
        path = next((self.root / "data/external-health/food-basics").glob("*/*.json"))
        path.write_text("{}")
        with self.assertRaises(h.HealthError):
            self.plan()

    def test_first_dispatch_requires_fresh_saved_intent_and_new_provider_reads(self):
        intent = self.intent()
        _, target = self.materialize(intent)
        sha = target.name[:-len(r.SUFFIX)]
        later = CHECK + timedelta(seconds=30)
        self.history["observed_at"] = h.iso(later)
        result = r.first_dispatch(self.root, later, observation(now=later), self.attempts, self.history, sha)
        self.assertEqual(result["action"], "dispatch_once")
        self.assertEqual(result["dispatch"], r.dispatch_request(intent["recovery_key"]))
        self.assertEqual(self.plan(runs=observation(now=later), now=later)["reason"], "unresolved_dispatch_intent")
        expired = CHECK + timedelta(minutes=6)
        self.history["observed_at"] = h.iso(expired)
        expired_plan = r.first_dispatch(self.root, expired, observation(now=expired), self.attempts, self.history, sha)
        self.assertEqual(expired_plan["reason"], "intent_expired_before_dispatch")
        self.assertIsNone(expired_plan["dispatch"])

    def test_new_active_run_between_intent_save_and_dispatch_suppresses_call(self):
        intent = self.intent()
        _, target = self.materialize(intent)
        sha = target.name[:-len(r.SUFFIX)]
        later = CHECK + timedelta(seconds=30)
        self.history["observed_at"] = h.iso(later)
        runs = observation([workflow_run("101", created=CHECK, status="queued"), workflow_run()], now=later)
        result = r.first_dispatch(self.root, later, runs, self.attempts, self.history, sha)
        self.assertEqual(result["reason"], "collector_run_active")
        self.assertIsNone(result["dispatch"])

    def test_pre_dispatch_race_cancellation_does_not_poison_later_recovery(self):
        intent = self.intent()
        _, target = self.materialize(intent)
        sha = target.name[:-len(r.SUFFIX)]
        later = CHECK + timedelta(seconds=30)
        self.history["observed_at"] = h.iso(later)
        runs = observation([workflow_run("101", created=CHECK, status="queued"), workflow_run()], now=later)
        result = r.cancel_before_dispatch(self.root, later, runs, self.attempts, self.history, sha,
                                          no_dispatch_call_made=True)
        self.assertEqual(result["action"], "persist_pre_dispatch_cancellation")
        self.materialize(result["cancellation"])
        # That other scheduled run failed without a successful new acquisition.
        after = later + timedelta(minutes=1)
        self.history["observed_at"] = h.iso(after)
        finished = observation([workflow_run("101", created=CHECK, conclusion="failure"), workflow_run()], now=after)
        new_plan = self.plan(now=after, runs=finished)
        self.assertEqual(new_plan["action"], "persist_intent_then_dispatch_once")
        self.assertEqual(new_plan["intent"]["recovery_key"], intent["recovery_key"])
        self.materialize(new_plan["intent"])
        # The new active intent remains unresolved; the cancelled one is history.
        self.assertEqual(self.plan(now=after, runs=finished)["reason"], "unresolved_dispatch_intent")

    def test_expired_first_dispatch_intent_can_be_closed_only_before_any_call(self):
        intent = self.intent()
        _, target = self.materialize(intent)
        sha = target.name[:-len(r.SUFFIX)]
        expired = CHECK + timedelta(minutes=6)
        self.history["observed_at"] = h.iso(expired)
        runs = observation(now=expired)
        with self.assertRaisesRegex(r.RecoveryError, "no_dispatch_call"):
            r.cancel_before_dispatch(self.root, expired, runs, self.attempts, self.history, sha,
                                      no_dispatch_call_made=False)
        result = r.cancel_before_dispatch(self.root, expired, runs, self.attempts, self.history, sha,
                                          no_dispatch_call_made=True)
        self.materialize(result["cancellation"])
        self.assertEqual(self.plan(now=expired, runs=runs)["action"], "persist_intent_then_dispatch_once")

    def test_ambiguous_call_cannot_be_cancelled_by_an_empty_run_list(self):
        intent = self.intent()
        _, target = self.materialize(intent)
        sha = target.name[:-len(r.SUFFIX)]
        with self.assertRaisesRegex(r.RecoveryError, "no_dispatch_call"):
            r.cancel_before_dispatch(self.root, CHECK, observation([]), self.attempts, self.history, sha,
                                      no_dispatch_call_made=False)
        # Even a false no-call assertion cannot cancel while the fresh guard
        # would permit dispatch; caller truthfulness is still required on expiry.
        with self.assertRaisesRegex(r.RecoveryError, "pre_dispatch_suppression"):
            r.cancel_before_dispatch(self.root, CHECK, observation([]), self.attempts, self.history, sha,
                                      no_dispatch_call_made=True)
        self.assertEqual(self.plan(runs=observation([]))["reason"], "unresolved_dispatch_intent")

    def test_pinned_standalone_planner_needs_no_package_install(self):
        inputs = self.attempts.parent
        runs_path = inputs / "actual-runs.json"
        history_path = inputs / "actual-private-listing.json"
        runs_path.write_bytes(h.canonical(observation()))
        history_path.write_bytes(h.canonical(self.history))
        result = subprocess.run([sys.executable, r.__file__, "--root", str(self.root),
                                 "--runs", str(runs_path), "--attempts-dir", str(self.attempts),
                                 "--attempt-history", str(history_path), "--now", h.iso(CHECK)],
                                cwd=inputs, capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(json.loads(result.stdout)["action"], "persist_intent_then_dispatch_once")


if __name__ == "__main__":
    unittest.main()

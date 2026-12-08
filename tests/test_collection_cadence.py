from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

from grocery_flyer_watch import collection_cadence as c
from grocery_flyer_watch import collection_recovery as r


NOW = datetime(2026, 12, 3, 12, 30, tzinfo=timezone.utc)


def run(number, minutes, event="schedule", conclusion="success"):
    when = c.health.iso(NOW - timedelta(minutes=minutes))
    return {"id": number, "path": r.WORKFLOW_PATH, "repository": {"id": r.REPOSITORY_ID, "full_name": r.REPOSITORY},
            "head_sha": "a" * 40, "head_branch": "main", "event": event, "status": "completed",
            "conclusion": conclusion, "created_at": when, "updated_at": when, "display_title": "Food Basics collection"}


def observation(rows):
    return {"format": "github-collection-runs-observation-v1", "observed_at": c.health.iso(NOW),
            "requests": [{"url": r.RUNS_URL + "?per_page=100&page=1", "response": {
                "total_count": len(rows), "workflow_runs": sorted(rows, key=lambda row: row["created_at"], reverse=True)}}]}


class CadenceTest(unittest.TestCase):
    def test_public_workflow_requests_one_hourly_run_and_source_only_pushes(self):
        path = Path(__file__).resolve().parents[1] / r.WORKFLOW_PATH
        triggers = path.read_text().split("\npermissions:", 1)[0]
        crons = re.findall(r"^\s*-\s*cron:\s*(.+)$", triggers, re.M)
        self.assertEqual([cron.strip("'\"") for cron in crons], ["43 * * * *"])
        self.assertIn("  workflow_dispatch:\n", triggers)
        push = triggers.split("\n  push:\n", 1)[1]
        self.assertIn("    branches: [main]\n", push)
        path_lines = push.split("\n    paths:\n", 1)[1].splitlines()
        paths = [line.strip()[2:].strip("'\"") for line in path_lines if line.strip().startswith("- ")]
        self.assertEqual(set(paths), {
            "src/grocery_flyer_watch/" + name for name in (
                "external_collect.py", "collection_health.py", "collection_cadence.py",
                "collection_recovery.py", "source_artifacts.py",
            )
        })

    def test_actual_hourly_schedule_starts_confirm_cadence(self):
        result = c.assess(observation([run(100+i, 7+60*i) for i in range(25)]), NOW)
        self.assertEqual(result["cadence_status"], "healthy")
        self.assertTrue(result["recent_schedule_starts_consistent"])
        self.assertTrue(result["recent_scheduled_runs_successful"])
        self.assertEqual(result["scheduled_runs_in_window"], 24)
        self.assertEqual(result["expected_scheduled_runs_in_window"], 24)
        self.assertEqual(result["minimum_scheduled_runs_in_window"], 23)
        self.assertFalse(result["dispatch_authorized"])
        for flag in c.health.AUTHORITY:
            self.assertFalse(result[flag])

    def test_push_and_manual_successes_cannot_hide_missing_schedule(self):
        rows = [run(100, 5, "push"), run(101, 30, "workflow_dispatch"), run(99, 1500)]
        result = c.assess(observation(rows), NOW)
        self.assertEqual(result["cadence_status"], "overdue")
        self.assertEqual(result["last_scheduled_run_id"], "99")
        self.assertFalse(result["recent_schedule_starts_consistent"])

    def test_one_resumed_schedule_does_not_clear_large_gap(self):
        result = c.assess(observation([run(102, 5), run(101, 1480)]), NOW)
        self.assertEqual(result["cadence_status"], "degraded")
        self.assertEqual(result["gaps"][0]["seconds"], 1475*60)
        self.assertFalse(result["recent_schedule_starts_consistent"])

    def test_recent_recovery_is_separate_from_historical_gap(self):
        result = c.assess(observation([run(104, 5), run(103, 65), run(102, 125), run(101, 1480)]), NOW)
        self.assertEqual(result["cadence_status"], "degraded")
        self.assertTrue(result["recent_schedule_starts_consistent"])
        self.assertTrue(result["recent_scheduled_runs_successful"])

    def test_bunched_starts_do_not_confirm_hourly_recovery(self):
        result = c.assess(observation([run(104, 5), run(103, 6), run(102, 7), run(101, 1480)]), NOW)
        self.assertFalse(result["recent_schedule_starts_consistent"])

    def test_sustained_two_hour_or_ninety_minute_schedule_is_not_hourly(self):
        for interval, count in ((120, 13), (90, 17)):
            with self.subTest(interval_minutes=interval):
                rows = [run(100+i, 7+interval*i) for i in range(count)]
                result = c.assess(observation(rows), NOW)
                self.assertEqual(result["cadence_status"], "degraded")
                self.assertEqual(result["reason"], "scheduled_run_density_below_hourly")
                self.assertFalse(result["cadence_healthy"])
                self.assertEqual(result["gaps"], [])
                self.assertFalse(result["recent_schedule_starts_consistent"])
                self.assertFalse(result["recent_scheduled_runs_successful"])
                self.assertEqual(result["confirmation_average_interval_seconds"], interval*60)

    def test_one_missing_start_is_tolerated_but_two_are_not(self):
        for omitted, expected_healthy in (({10}, True), ({10, 15}, False)):
            with self.subTest(omitted=omitted):
                rows = [run(100+i, 7+60*i) for i in range(25) if i not in omitted]
                result = c.assess(observation(rows), NOW)
                self.assertEqual(result["scheduled_runs_in_window"], 24-len(omitted))
                self.assertEqual(result["cadence_healthy"], expected_healthy)
                self.assertEqual(result["gaps"], [])
                self.assertTrue(result["recent_schedule_starts_consistent"])
                if not expected_healthy:
                    self.assertEqual(result["reason"], "scheduled_run_density_below_hourly")

    def test_isolated_delayed_start_that_catches_up_preserves_hourly_cadence(self):
        # The penultimate start is 30 minutes late: the two recent intervals
        # become 90 and 30 minutes, preserving the actual hourly average.
        rows = [run(100+i, 37 if i == 1 else 7+60*i) for i in range(25)]
        result = c.assess(observation(rows), NOW)
        self.assertTrue(result["cadence_healthy"])
        self.assertEqual(result["scheduled_runs_in_window"], 24)
        self.assertEqual(result["confirmation_intervals_seconds"], [90*60, 30*60])
        self.assertEqual(result["confirmation_average_interval_seconds"], 60*60)
        self.assertTrue(result["recent_schedule_starts_consistent"])
        self.assertTrue(result["recent_scheduled_runs_successful"])

    def test_manual_or_push_runs_do_not_fill_hourly_density_shortfall(self):
        rows = [run(100+i, 7+120*i) for i in range(13)]
        rows.extend(run(200+i, 67+120*i, event="workflow_dispatch" if i % 2 else "push")
                    for i in range(12))
        result = c.assess(observation(rows), NOW)
        self.assertEqual(result["scheduled_runs_in_window"], 12)
        self.assertFalse(result["cadence_healthy"])
        self.assertEqual(result["reason"], "scheduled_run_density_below_hourly")
        self.assertFalse(result["recent_schedule_starts_consistent"])

    def test_regular_failed_runs_prove_starts_but_not_collection_success(self):
        rows = [run(100+i, 7+60*i, conclusion="failure") for i in range(25)]
        result = c.assess(observation(rows), NOW)
        self.assertTrue(result["cadence_healthy"])
        self.assertFalse(result["recent_scheduled_runs_successful"])
        self.assertEqual(result["acquisition_health"], "assess_separately_from_pinned_records")

    def test_no_runs_and_wrong_branch_are_not_schedule_success(self):
        row = run(1, 5); row["head_branch"] = "preview"
        for rows in ([], [row], [run(2, 5, "push")]):
            with self.subTest(rows=rows):
                self.assertEqual(c.assess(observation(rows), NOW)["cadence_status"], "missing")

    def test_stale_or_incomplete_provider_history_fails_closed(self):
        stale = observation([run(1, 5)])
        with self.assertRaisesRegex(r.RecoveryError, "stale_or_future"):
            c.assess(stale, NOW + timedelta(minutes=6))
        truncated = observation([run(100+i, i*3+1) for i in range(100)])
        truncated["requests"][0]["response"]["total_count"] = 150
        for status in sorted(r.ACTIVE):
            truncated["requests"].append({"url": r.RUNS_URL+f"?per_page=100&status={status}&page=1",
                                          "response": {"total_count": 0, "workflow_runs": []}})
        with self.assertRaisesRegex(r.RecoveryError, "incomplete_cadence_window"):
            c.assess(truncated, NOW)

    def test_wrong_repository_and_duplicate_run_fail_closed(self):
        wrong = observation([run(1, 5)])
        wrong["requests"][0]["response"]["workflow_runs"][0]["repository"]["id"] = 1
        with self.assertRaisesRegex(r.RecoveryError, "wrong_repository"):
            c.assess(wrong, NOW)
        with self.assertRaisesRegex(r.RecoveryError, "duplicate_workflow_run"):
            c.assess(observation([run(1, 5), run(1, 5)]), NOW)

    def test_standalone_isolated_command_uses_pinned_adjacent_modules(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for module in (c, c.health, r):
                source = Path(module.__file__)
                (root/source.name).write_bytes(source.read_bytes())
            path = root / "runs.json"
            path.write_text(json.dumps(observation([run(100+i, 7+60*i) for i in range(25)])))
            result = subprocess.run([sys.executable, "-I", str(root/"collection_cadence.py"),
                                     "--runs", str(path), "--now", c.health.iso(NOW)],
                                    capture_output=True, text=True, check=False)
            self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
            self.assertTrue(json.loads(result.stdout)["cadence_healthy"])


if __name__ == "__main__":
    unittest.main()

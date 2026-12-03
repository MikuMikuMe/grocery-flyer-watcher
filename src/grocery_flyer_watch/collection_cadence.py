"""Assess the existing hourly collector from actual GitHub run observations.

This read-only helper reports scheduler starts separately from acquisition success.
It never dispatches, changes a schedule, writes a recovery intent, or authorizes mail.
Keep its operational result private; a configuration line is not execution evidence.
"""
from __future__ import annotations

import argparse
from datetime import timedelta
import importlib.util
import json
from pathlib import Path
import sys
from urllib.parse import parse_qs, urlsplit

try:
    from . import collection_health as health
    from . import collection_recovery as recovery
except ImportError:
    # Support the current pinned adjacent helpers, including isolated Python -I.
    for name in ("collection_health", "collection_recovery"):
        spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(name + ".py"))
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
    health = sys.modules["collection_health"]
    recovery = sys.modules["collection_recovery"]


FORMAT = "external-collection-cadence-assessment-v1"
INTERVAL_SECONDS = 3600
MAX_GAP_SECONDS = 7200
WINDOW_SECONDS = 86400
CONFIRMATION_RUNS = 3
EXPECTED_WINDOW_RUNS = WINDOW_SECONDS // INTERVAL_SECONDS
MINIMUM_WINDOW_RUNS = EXPECTED_WINDOW_RUNS - 1
MAX_CONFIRMATION_AVERAGE_SECONDS = 75 * 60


def assess(observation, now):
    """Require complete fresh visibility; manual/push runs cannot repair cadence."""
    runs = recovery.workflow_history(observation, now)
    cutoff = now - timedelta(seconds=WINDOW_SECONDS)
    unfiltered = [item["response"] for item in observation["requests"]
                  if "status" not in parse_qs(urlsplit(item["url"]).query)]
    rows = [row for response in unfiltered for row in response["workflow_runs"]]
    entire_history = len(rows) == unfiltered[0]["total_count"]
    if not entire_history and (not rows or min(health.timestamp(row["created_at"]) for row in rows) > cutoff):
        raise recovery.RecoveryError("incomplete_cadence_window")
    scheduled = sorted((run for run in runs if run["event"] == "schedule" and run["head_branch"] == "main"),
                       key=lambda run: (run["created_at"], int(run["id"])))
    recent = [run for run in scheduled if health.timestamp(run["created_at"]) >= cutoff]
    latest = scheduled[-1] if scheduled else None
    latest_age = max(0, int((now - health.timestamp(latest["created_at"])).total_seconds())) if latest else None
    gaps = []
    for previous, current in zip(scheduled, scheduled[1:]):
        if health.timestamp(current["created_at"]) < cutoff:
            continue
        seconds = int((health.timestamp(current["created_at"]) - health.timestamp(previous["created_at"])).total_seconds())
        if seconds > MAX_GAP_SECONDS:
            gaps.append({"previous_run_id": previous["id"], "next_run_id": current["id"],
                         "from": previous["created_at"], "to": current["created_at"], "seconds": seconds})
    # A truncated-but-window-complete observation still cannot hide an empty
    # beginning of the assessment window, even without a pre-window schedule run.
    leading_gap = int((health.timestamp(recent[0]["created_at"]) - cutoff).total_seconds()) if recent else WINDOW_SECONDS
    if not latest:
        status, reason = "missing", "no_scheduled_runs_observed"
    elif latest_age > MAX_GAP_SECONDS:
        status, reason = "overdue", "scheduled_run_overdue"
    elif gaps or leading_gap > MAX_GAP_SECONDS:
        status, reason = "degraded", "scheduled_run_gaps_detected"
    elif len(recent) < CONFIRMATION_RUNS:
        status, reason = "unconfirmed", "insufficient_scheduled_runs"
    elif len(recent) < MINIMUM_WINDOW_RUNS:
        status, reason = "degraded", "scheduled_run_density_below_hourly"
    else:
        status, reason = "healthy", None
    confirmation = scheduled[-CONFIRMATION_RUNS:]
    confirmation_intervals = [
        (health.timestamp(b["created_at"]) - health.timestamp(a["created_at"])).total_seconds()
        for a, b in zip(confirmation, confirmation[1:])]
    confirmation_average = (sum(confirmation_intervals) / len(confirmation_intervals)
                            if confirmation_intervals else None)
    consistent = len(confirmation) == CONFIRMATION_RUNS and latest_age <= MAX_GAP_SECONDS and all(
        INTERVAL_SECONDS // 2 <= interval <= MAX_GAP_SECONDS for interval in confirmation_intervals
    ) and confirmation_average <= MAX_CONFIRMATION_AVERAGE_SECONDS
    successful = [run for run in scheduled if run["status"] == "completed" and run["conclusion"] == "success"]
    return {
        "format": FORMAT, "retailer_id": health.PILOT, "repository_id": recovery.REPOSITORY_ID,
        "workflow_path": recovery.WORKFLOW_PATH, "checked_at": health.iso(now),
        "provider_observed_at": observation["observed_at"], "window_started_at": health.iso(cutoff),
        "expected_interval_seconds": INTERVAL_SECONDS, "maximum_allowed_gap_seconds": MAX_GAP_SECONDS,
        "window_history_complete": True, "entire_history_complete": entire_history,
        "cadence_status": status, "reason": reason, "cadence_healthy": status == "healthy",
        "expected_scheduled_runs_in_window": EXPECTED_WINDOW_RUNS,
        "minimum_scheduled_runs_in_window": MINIMUM_WINDOW_RUNS,
        "scheduled_runs_in_window": len(recent), "last_scheduled_run_at": latest["created_at"] if latest else None,
        "last_scheduled_run_id": latest["id"] if latest else None,
        "last_scheduled_run_age_seconds": latest_age,
        "last_successful_scheduled_run_at": successful[-1]["created_at"] if successful else None,
        "gaps": gaps, "leading_window_gap_seconds": leading_gap,
        "recent_schedule_starts_consistent": consistent,
        "recent_scheduled_runs_successful": consistent and all(
            run["status"] == "completed" and run["conclusion"] == "success" for run in confirmation),
        "confirmation_run_ids": [run["id"] for run in confirmation],
        "confirmation_intervals_seconds": confirmation_intervals,
        "confirmation_average_interval_seconds": confirmation_average,
        "maximum_confirmation_average_interval_seconds": MAX_CONFIRMATION_AVERAGE_SECONDS,
        "acquisition_health": "assess_separately_from_pinned_records",
        "dispatch_authorized": False, "schedule_change_authorized": False,
        **dict.fromkeys(health.AUTHORITY, False),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=Path, required=True, help="Fresh actual complete GitHub observation wrapper")
    parser.add_argument("--now", help="UTC timestamp ending Z for a reproducible read-only check")
    args = parser.parse_args(argv)
    try:
        raw = args.runs.read_bytes()
        if len(raw) > 16 * 1024 * 1024:
            raise recovery.RecoveryError("workflow_observation_too_large")
        result = assess(json.loads(raw), health.timestamp(args.now) if args.now else health.utcnow())
        print(json.dumps(result, sort_keys=True))
        return 0 if result["cadence_healthy"] else 2
    except (ValueError, TypeError, KeyError, OSError) as exc:
        print(json.dumps({"status": "cadence_blocked", "error": health.safe_code(str(exc), type(exc).__name__),
                          "dispatch_authorized": False, "schedule_change_authorized": False,
                          **dict.fromkeys(health.AUTHORITY, False)}, sort_keys=True))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

"""Bounded recovery planning for the existing public collector; no network or mail.

The caller supplies actual, fresh provider observations and privately persists an
intent before dispatch. Local output is never evidence of provider persistence.
An unmatched intent blocks retry of its acquisition episode even when GitHub lists no run.
A proven later scheduled acquisition can establish a distinct episode without resolving the old intent.
"""
from __future__ import annotations

import argparse
from datetime import timedelta
import hashlib
import json
import os
from pathlib import Path
import re
import sys
from urllib.parse import parse_qs, urlsplit

try:
    from . import collection_health as health
except ImportError:  # The connected reviewer can run two pinned standalone files.
    import collection_health as health


REPOSITORY = "MikuMikuMe/grocery-flyer-watcher"
REPOSITORY_ID = 1435089073
WORKFLOW = "external-collection.yml"
WORKFLOW_PATH = ".github/workflows/" + WORKFLOW
RUNS_URL = f"https://api.github.com/repos/{REPOSITORY}/actions/runs"
WORKFLOW_RUNS_URL = f"https://api.github.com/repos/{REPOSITORY}/actions/workflows/{WORKFLOW}/runs"
ACTIVE = {"queued", "in_progress", "waiting", "pending", "requested"}
OBSERVATION_SECONDS = 300
COOLDOWN_SECONDS = 7200
SUFFIX = ".collection-recovery.json"
INTENT_FORMAT = "private-collection-recovery-intent-v1"
RESULT_FORMAT = "private-collection-recovery-result-v1"
CANCEL_FORMAT = "private-collection-recovery-not-dispatched-v1"
CANCEL_REASONS = {"collection_became_healthy", "collector_run_active", "recent_manual_attempt_cooldown",
                  "acquisition_changed_after_intent", "intent_expired_before_dispatch",
                  "fresh_original_source_candidate_blocked"}


class RecoveryError(ValueError):
    """A bounded operational code without arbitrary provider/private content."""


def require(condition, code):
    if not condition:
        raise RecoveryError(code)


def digest(value):
    return hashlib.sha256(health.canonical(value)).hexdigest()


def fresh_time(value, now):
    observed = health.timestamp(value)
    require(-60 <= (now - observed).total_seconds() <= OBSERVATION_SECONDS,
            "stale_or_future_provider_observation")
    return observed


def recovery_key(last_success):
    if last_success is not None:
        health.timestamp(last_success)
    return digest({"repository": REPOSITORY, "workflow_id": WORKFLOW, "ref": "main",
                   "last_successful_acquisition_at": last_success})[:32]


def dispatch_request(key):
    require(isinstance(key, str) and re.fullmatch(r"[a-f0-9]{32}", key), "invalid_recovery_key")
    owner, repo = REPOSITORY.split("/")
    return {"owner": owner, "repo": repo, "workflow_id": WORKFLOW, "ref": "main",
            "inputs": {"recovery_key": key}}


def run_record(raw, observed, *, exact_workflow=True):
    require(isinstance(raw, dict), "invalid_workflow_run")
    run_id = str(raw.get("id", ""))
    require(re.fullmatch(r"[1-9][0-9]{0,24}", run_id) is not None, "invalid_workflow_run_id")
    require(isinstance(raw.get("path"), str) and raw["path"], "missing_workflow_path")
    require(not exact_workflow or raw["path"] == WORKFLOW_PATH, "wrong_workflow")
    repository = raw.get("repository", {})
    require(isinstance(repository, dict) and repository.get("full_name") == REPOSITORY
            and repository.get("id") == REPOSITORY_ID, "wrong_repository")
    require((isinstance(raw.get("head_branch"), str) and raw["head_branch"]) or
            (not exact_workflow and raw.get("head_branch") is None), "missing_run_branch")
    require(isinstance(raw.get("head_sha"), str) and health.SHA1.fullmatch(raw["head_sha"]),
            "invalid_run_commit")
    require(raw.get("event") in health.EVENTS if exact_workflow else
            isinstance(raw.get("event"), str) and 1 <= len(raw["event"]) <= 80, "unknown_workflow_event")
    require(raw.get("status") in ACTIVE | {"completed"}, "unknown_workflow_status")
    conclusion = raw.get("conclusion")
    require((raw["status"] == "completed" and isinstance(conclusion, str) and conclusion)
            or (raw["status"] in ACTIVE and conclusion is None), "inconsistent_workflow_status")
    created = health.timestamp(raw.get("created_at"))
    updated = health.timestamp(raw.get("updated_at"))
    require(created <= updated <= observed + timedelta(seconds=60), "invalid_run_timestamps")
    title = raw.get("display_title")
    require(isinstance(title, str) and len(title) <= 512, "missing_workflow_display_title")
    return {"id": run_id, "path": raw["path"], "head_branch": raw["head_branch"],
            "head_sha": raw["head_sha"], "event": raw["event"], "status": raw["status"],
            "conclusion": conclusion, "created_at": raw["created_at"],
            "updated_at": raw["updated_at"], "display_title": title,
            "repository": {"full_name": REPOSITORY, "id": REPOSITORY_ID}}


def workflow_history(observation, now):
    """Validate actual API pages, including proof that no older active run is hidden.

For a short history, a complete unfiltered list is enough. For a longer history,
the unfiltered first pages must cover the cooldown and each active status must
have a complete status-filtered list. No caller-supplied 'no active runs' boolean
can replace those responses.
"""
    require(isinstance(observation, dict) and set(observation) ==
            {"format", "observed_at", "requests"} and
            observation["format"] == "github-collection-runs-observation-v1",
            "invalid_workflow_observation")
    observed = fresh_time(observation["observed_at"], now)
    require(isinstance(observation["requests"], list) and 1 <= len(observation["requests"]) <= 100,
            "missing_workflow_history")
    buckets = {}
    runs = {}
    endpoint = None
    for item in observation["requests"]:
        require(isinstance(item, dict) and set(item) == {"url", "response"}, "invalid_workflow_request")
        parts = urlsplit(item["url"])
        require(parts.scheme == "https" and parts.netloc == "api.github.com" and
                parts.path in {urlsplit(RUNS_URL).path, urlsplit(WORKFLOW_RUNS_URL).path} and
                not parts.fragment, "wrong_workflow_endpoint")
        require(endpoint is None or endpoint == parts.path, "inconsistent_workflow_endpoints")
        endpoint = parts.path
        query = parse_qs(parts.query, strict_parsing=True)
        require(set(query) <= {"per_page", "page", "status"} and
                all(len(values) == 1 for values in query.values()), "unsupported_workflow_filter")
        try:
            per_page = int(query.get("per_page", ["30"])[0])
            page = int(query.get("page", ["1"])[0])
        except ValueError as exc:
            raise RecoveryError("invalid_workflow_pagination") from exc
        require(1 <= per_page <= 100 and page >= 1, "invalid_workflow_pagination")
        status = query.get("status", [None])[0]
        require(status is None or status in ACTIVE, "unsupported_workflow_filter")
        response = item["response"]
        require(isinstance(response, dict) and type(response.get("total_count")) is int and
                response["total_count"] >= 0 and isinstance(response.get("workflow_runs"), list),
                "invalid_workflow_response")
        total = response["total_count"]
        rows = response["workflow_runs"]
        require(len(rows) == min(per_page, max(0, total - (page - 1) * per_page)),
                "incomplete_workflow_page")
        bucket = buckets.setdefault(status, {"total": total, "per_page": per_page, "pages": {}})
        require(bucket["total"] == total and bucket["per_page"] == per_page and
                page not in bucket["pages"], "inconsistent_workflow_pages")
        normalized = [run_record(row, observed, exact_workflow=endpoint == urlsplit(WORKFLOW_RUNS_URL).path)
                      for row in rows]
        require(status is None or all(row["status"] == status for row in normalized),
                "workflow_status_filter_mismatch")
        bucket["pages"][page] = normalized
        for run in normalized:
            require(run["id"] not in runs or runs[run["id"]] == run, "conflicting_workflow_runs")
            runs[run["id"]] = run
    for bucket in buckets.values():
        pages = bucket["pages"]
        require(sorted(pages) == list(range(1, len(pages) + 1)), "missing_workflow_page")
        rows = [row for page in sorted(pages) for row in pages[page]]
        require(len({row["id"] for row in rows}) == len(rows), "duplicate_workflow_run")
        times = [health.timestamp(row["created_at"]) for row in rows]
        require(times == sorted(times, reverse=True), "unordered_workflow_history")
        bucket["rows"] = rows
        bucket["complete"] = len(rows) == bucket["total"]
    require(None in buckets, "missing_unfiltered_workflow_history")
    recent = buckets[None]
    if not recent["complete"]:
        require(recent["rows"] and health.timestamp(recent["rows"][-1]["created_at"]) <=
                now - timedelta(seconds=COOLDOWN_SECONDS), "incomplete_recent_workflow_history")
        require(all(status in buckets and buckets[status]["complete"] for status in ACTIVE),
                "incomplete_active_workflow_history")
    # Completeness is established on the full provider response before filtering.
    # A CI run can neither hide a collector run nor be mistaken for its recovery.
    collector = [run_record(run, observed) for run in runs.values() if run["path"] == WORKFLOW_PATH]
    return sorted(collector, key=lambda run: (run["created_at"], int(run["id"])), reverse=True)


def private_directory(directory):
    path = Path(directory).resolve()
    require(not any((parent / ".git").exists() for parent in (path, *path.parents)),
            "private_recovery_record_in_git_checkout")
    return path


def validate_record(record):
    common = {"format", "repository", "workflow_id", "ref", "recovery_key", *health.AUTHORITY}
    require(isinstance(record, dict), "invalid_recovery_record")
    require(record.get("repository") == REPOSITORY and record.get("workflow_id") == WORKFLOW and
            record.get("ref") == "main", "wrong_recovery_target")
    health.require_false(record)
    dispatch_request(record.get("recovery_key"))
    if record.get("format") == INTENT_FORMAT:
        require(set(record) == common | {"last_successful_acquisition_at", "prepared_at",
                "observed_runs_at", "observed_runs_sha256", "latest_receipt_path"}, "invalid_recovery_intent")
        require(record["recovery_key"] == recovery_key(record["last_successful_acquisition_at"]),
                "recovery_key_mismatch")
        prepared = health.timestamp(record["prepared_at"])
        observed = health.timestamp(record["observed_runs_at"])
        require(-60 <= (prepared - observed).total_seconds() <= OBSERVATION_SECONDS,
                "stale_intent_observation")
        require(isinstance(record["observed_runs_sha256"], str) and
                health.SHA256.fullmatch(record["observed_runs_sha256"]), "invalid_observation_digest")
        reference = record["latest_receipt_path"]
        require(reference is None or isinstance(reference, str) and re.fullmatch(
                r"data/external-health/food-basics/\d{4}-\d{2}-\d{2}/[a-f0-9]{64}\.json", reference),
                "invalid_health_reference")
    elif record.get("format") in {RESULT_FORMAT, CANCEL_FORMAT}:
        common_result = {"intent_sha256", "observed_at"}
        detail_keys = {"run"} if record["format"] == RESULT_FORMAT else \
            {"reason", "guard_sha256", "no_dispatch_call_made"}
        require(set(record) == common | common_result | detail_keys, "invalid_recovery_result")
        require(isinstance(record["intent_sha256"], str) and health.SHA256.fullmatch(record["intent_sha256"]),
                "invalid_intent_reference")
        health.timestamp(record["observed_at"])
        if record["format"] == RESULT_FORMAT:
            run = run_record(record["run"], health.timestamp(record["observed_at"]))
            require(run == record["run"], "noncanonical_recovery_run")
            require(run["event"] == "workflow_dispatch" and run["head_branch"] == "main" and
                    run["display_title"] == "Food Basics recovery " + record["recovery_key"],
                    "recovery_run_mismatch")
        else:
            require(record["reason"] in CANCEL_REASONS and record["no_dispatch_call_made"] is True and
                    isinstance(record["guard_sha256"], str) and health.SHA256.fullmatch(record["guard_sha256"]),
                    "invalid_pre_dispatch_cancellation")
    else:
        raise RecoveryError("unknown_recovery_record")
    return record


def read_attempts(directory, observation, now):
    """Inspect a freshly materialized complete private listing, including an empty one."""
    require(isinstance(observation, dict) and set(observation) ==
            {"format", "observed_at", "directory_id", "listing_complete", "evidence_ref", "files"}
            and observation["format"] == "private-collection-recovery-history-v1",
            "invalid_attempt_history")
    fresh_time(observation["observed_at"], now)
    require(observation["listing_complete"] is True, "incomplete_attempt_history")
    require(all(isinstance(observation[key], str) and 1 <= len(observation[key]) <= 1000
                for key in ("directory_id", "evidence_ref")), "missing_private_listing_evidence")
    require(isinstance(observation["files"], list), "invalid_attempt_files")
    directory = private_directory(directory)
    require(directory.is_dir(), "missing_attempt_directory")
    expected = {}
    identities = set()
    for item in observation["files"]:
        require(isinstance(item, dict) and set(item) == {"name", "library_file_id", "library_version_id"},
                "invalid_attempt_file")
        name = item["name"]
        require(isinstance(name, str) and re.fullmatch(r"[a-f0-9]{64}\.collection-recovery\.json", name),
                "invalid_attempt_filename")
        require(isinstance(item["library_file_id"], str) and item["library_file_id"].startswith(("libfile_", "libfile-")),
                "invalid_attempt_provider_id")
        require(name not in expected and item["library_file_id"] not in identities, "duplicate_attempt_file")
        expected[name] = item
        identities.add(item["library_file_id"])
    require({path.name for path in directory.glob("*" + SUFFIX)} == set(expected),
            "attempt_materialization_incomplete")
    records = {}
    for name, item in expected.items():
        path = directory / name
        require(not path.is_symlink() and path.is_file(), "invalid_attempt_path")
        try:
            file_id = os.getxattr(path, "user.library-file-id").decode("utf-8")
            version = os.getxattr(path, "user.library-file-version").decode("utf-8")
        except (OSError, AttributeError, UnicodeError) as exc:
            raise RecoveryError("missing_attempt_provider_metadata") from exc
        require(file_id == item["library_file_id"] and re.fullmatch(r"0|[1-9][0-9]*", version),
                "attempt_provider_identity_mismatch")
        # Metadata null is never converted to zero; a real downloader xattr supplies it.
        supplied = item["library_version_id"]
        require(supplied is None or (type(supplied) in (int, str) and str(supplied) == version),
                "attempt_provider_version_mismatch")
        raw = path.read_bytes()
        require(len(raw) <= 32_000 and hashlib.sha256(raw).hexdigest() + SUFFIX == name,
                "attempt_digest_mismatch")
        record = validate_record(json.loads(raw))
        require(raw == health.canonical(record), "noncanonical_attempt_record")
        records[name[:-len(SUFFIX)]] = record
    return records


def matching_run(intent, run):
    return (run["event"] == "workflow_dispatch" and run["head_branch"] == "main" and
            run["display_title"] == "Food Basics recovery " + intent["recovery_key"] and
            health.timestamp(run["created_at"]) >= health.timestamp(intent["prepared_at"]) - timedelta(seconds=60))


def later_scheduled_episode(root, now, assessment, runs, intent, observation):
    """Prove a new acquisition episode, never infer the old dispatch outcome."""
    last = assessment["last_successful_acquisition_at"]
    if last is None or health.timestamp(last) <= health.timestamp(intent["prepared_at"]):
        return None
    if recovery_key(last) == intent["recovery_key"]:
        return None
    prepared = health.timestamp(intent["prepared_at"])
    # assess() already validates the latest successful receipt. A later
    # scheduled success may precede a still-newer push/manual acquisition;
    # that does not undo the demonstrated episode boundary. Revalidate the
    # actual historical receipt references before using its provider proof.
    attempts = {}
    for request in observation["requests"]:
        for raw in request["response"]["workflow_runs"]:
            run_id = str(raw.get("id"))
            number = raw.get("run_attempt")
            if type(number) is int and number > 0:
                attempts.setdefault(run_id, set()).add(number)
            else:
                attempts.setdefault(run_id, set()).add(None)
    receipts = [receipt for _, receipt in health.health_records(root, now)
                if receipt["outcome"] != "failed" and receipt["trigger"] == "schedule"
                and prepared < health.timestamp(receipt["acquisition_started_at"])
                and health.timestamp(receipt["acquisition_finished_at"]) <= health.timestamp(last)]
    receipts.sort(key=lambda row: health.timestamp(row["acquisition_finished_at"]), reverse=True)
    for receipt in receipts:
        acquired = health.timestamp(receipt["acquisition_started_at"])
        finished = health.timestamp(receipt["acquisition_finished_at"])
        matches = [run for run in runs if run["id"] == receipt["run_id"] and
                   attempts.get(run["id"]) == {receipt["run_attempt"]} and
                   run["event"] == "schedule" and run["head_branch"] == "main" and
                   run["status"] == "completed" and run["conclusion"] == "success" and
                   run["head_sha"] == receipt["source_commit"] and
                   prepared < health.timestamp(run["created_at"]) <= acquired and
                   finished <= health.timestamp(run["updated_at"])]
        if len(matches) != 1:
            continue
        health.verify_success_references(root, receipt)
        return {"run_id": receipt["run_id"], "run_attempt": receipt["run_attempt"],
                "acquisition_finished_at": receipt["acquisition_finished_at"],
                "acquisition_source_commit": receipt["source_commit"],
                "current_episode_acquisition_at": last}
    return None


def plan(root, now, runs_observation, attempts_directory, attempts_observation):
    assessment = health.assess(Path(root).resolve(), now)
    runs = workflow_history(runs_observation, now)
    records = read_attempts(attempts_directory, attempts_observation, now)
    intents = {sha: record for sha, record in records.items() if record["format"] == INTENT_FORMAT}
    resolutions = [record for record in records.values() if record["format"] == RESULT_FORMAT]
    cancellations = [record for record in records.values() if record["format"] == CANCEL_FORMAT]
    require(all(health.timestamp(result["observed_at"]) <= now + timedelta(seconds=60)
                for result in resolutions + cancellations), "future_recovery_result")
    output = {"format": "collection-recovery-plan-v1", "checked_at": health.iso(now),
              "collection_health": assessment, "action": "none", "reason": None,
              "requires_operator_attention": False, "dispatch": None, "intent": None,
              "new_reconciliations": [], "durable_saved": False,
              **dict.fromkeys(health.AUTHORITY, False)}
    used_keys = set()
    unresolved = []
    historical = []
    for sha, intent in intents.items():
        require(health.timestamp(intent["prepared_at"]) <= now + timedelta(seconds=60), "future_recovery_intent")
        saved = [result for result in resolutions if result["intent_sha256"] == sha]
        cancelled = [result for result in cancellations if result["intent_sha256"] == sha]
        require(len(cancelled) <= 1 and not (saved and cancelled), "conflicting_recovery_results")
        if cancelled:
            cancellation = cancelled[0]
            require(cancellation["recovery_key"] == intent["recovery_key"] and
                    health.timestamp(cancellation["observed_at"]) >= health.timestamp(intent["prepared_at"]),
                    "invalid_saved_cancellation")
            # This owning-invocation record states that no connector call occurred.
            # It must never be created to clear a timeout or ambiguous acceptance.
            continue
        require(intent["recovery_key"] not in used_keys, "duplicate_recovery_intents")
        used_keys.add(intent["recovery_key"])
        require(all(result["recovery_key"] == intent["recovery_key"] and matching_run(intent, result["run"])
                    for result in saved), "invalid_saved_reconciliation")
        matches = [run for run in runs if matching_run(intent, run)]
        identifiers = {run["id"] for run in matches} | {result["run"]["id"] for result in saved}
        require(len(identifiers) <= 1, "duplicate_recovery_dispatches")
        if not identifiers:
            boundary = later_scheduled_episode(Path(root).resolve(), now, assessment, runs, intent, runs_observation)
            if boundary is None:
                unresolved.append(sha)
            else:
                historical.append({"intent_sha256": sha, "later_scheduled_acquisition": boundary})
        elif matches and not saved:
            output["new_reconciliations"].append(validate_record({
                "format": RESULT_FORMAT, "repository": REPOSITORY, "workflow_id": WORKFLOW,
                "ref": "main", "recovery_key": intent["recovery_key"], "intent_sha256": sha,
                "observed_at": runs_observation["observed_at"], "run": matches[0],
                **dict.fromkeys(health.AUTHORITY, False)}))
    require(all(result["intent_sha256"] in intents for result in resolutions + cancellations),
            "orphan_recovery_result")
    if historical:
        # The prior operation remains unresolved and immutable. Its key is
        # still used; do not retry it, claim cancellation, or hide uncertainty.
        output["historical_unresolved_intents"] = sorted(historical, key=lambda row: row["intent_sha256"])
        output["requires_operator_attention"] = True
    if unresolved:
        output.update(action="blocked", reason="unresolved_dispatch_intent", requires_operator_attention=True,
                      unresolved_intent_sha256=sorted(unresolved))
    elif any(run["status"] in ACTIVE for run in runs):
        output.update(action="wait", reason="collector_run_active")
    elif assessment["collection_healthy"]:
        output["reason"] = "collection_healthy"
    elif any(run["event"] == "workflow_dispatch" and
             (now - health.timestamp(run["created_at"])).total_seconds() < COOLDOWN_SECONDS for run in runs):
        output.update(action="wait", reason="recent_manual_attempt_cooldown")
    elif recovery_key(assessment["last_successful_acquisition_at"]) in used_keys:
        output.update(action="blocked", reason="catch_up_already_attempted_for_acquisition",
                      requires_operator_attention=True)
    elif assessment["candidate_only_failure"]:
        # Original images have already been freshly retrieved for this exact
        # current edition. Keep the candidate failure explicit; another full
        # acquisition is not its remedy and grants no research/delivery authority.
        output.update(action="none", reason="fresh_original_source_candidate_blocked",
                      requires_operator_attention=True)
    else:
        key = recovery_key(assessment["last_successful_acquisition_at"])
        intent = validate_record({"format": INTENT_FORMAT, "repository": REPOSITORY,
            "workflow_id": WORKFLOW, "ref": "main", "recovery_key": key,
            "last_successful_acquisition_at": assessment["last_successful_acquisition_at"],
            "prepared_at": health.iso(now), "observed_runs_at": runs_observation["observed_at"],
            "observed_runs_sha256": digest(runs_observation),
            "latest_receipt_path": assessment["latest_receipt_path"],
            **dict.fromkeys(health.AUTHORITY, False)})
        output.update(action="persist_intent_then_dispatch_once", reason="collection_needs_recovery",
                      dispatch=dispatch_request(key), intent=intent)
    return output


def first_dispatch(root, now, runs_observation, attempts_directory, attempts_observation, intent_sha256):
    """Final check in the same invocation that persisted the new intent.

This is not a retry API. Once the connector call is made or its outcome becomes
uncertain, only ordinary plan/reconciliation is permitted. The helper has no
provider credentials and cannot itself enforce who invokes the external tool.
"""
    require(isinstance(intent_sha256, str) and health.SHA256.fullmatch(intent_sha256),
            "invalid_intent_reference")
    result = plan(root, now, runs_observation, attempts_directory, attempts_observation)
    records = read_attempts(attempts_directory, attempts_observation, now)
    require(intent_sha256 in records and records[intent_sha256]["format"] == INTENT_FORMAT,
            "missing_persisted_dispatch_intent")
    intent = records[intent_sha256]
    require(health.timestamp(runs_observation["observed_at"]) >= health.timestamp(intent["prepared_at"]),
            "dispatch_needs_post_intent_workflow_read")
    require(health.timestamp(attempts_observation["observed_at"]) >= health.timestamp(intent["prepared_at"]),
            "dispatch_needs_post_intent_private_read")
    if any(row["intent_sha256"] == intent_sha256 for row in result.get("historical_unresolved_intents", [])):
        result.update(action="blocked", reason="acquisition_changed_after_intent", dispatch=None)
        return result
    if result.get("unresolved_intent_sha256") != [intent_sha256]:
        result.update(action="blocked", reason="intent_already_resolved_or_other_uncertainty",
                      dispatch=None, requires_operator_attention=True)
        return result
    runs = workflow_history(runs_observation, now)
    assessment = result["collection_health"]
    if (now - health.timestamp(intent["prepared_at"])).total_seconds() > OBSERVATION_SECONDS:
        result.update(action="blocked", reason="intent_expired_before_dispatch", dispatch=None)
    elif assessment["collection_healthy"]:
        result.update(action="none", reason="collection_became_healthy", dispatch=None)
    elif any(run["status"] in ACTIVE for run in runs):
        result.update(action="wait", reason="collector_run_active", dispatch=None)
    elif any(run["event"] == "workflow_dispatch" and
             (now - health.timestamp(run["created_at"])).total_seconds() < COOLDOWN_SECONDS for run in runs):
        result.update(action="wait", reason="recent_manual_attempt_cooldown", dispatch=None)
    elif recovery_key(assessment["last_successful_acquisition_at"]) != intent["recovery_key"]:
        result.update(action="blocked", reason="acquisition_changed_after_intent", dispatch=None)
    elif assessment["candidate_only_failure"]:
        result.update(action="none", reason="fresh_original_source_candidate_blocked", dispatch=None,
                      requires_operator_attention=True)
    else:
        result.update(action="dispatch_once", reason="fresh_first_dispatch_check",
                      dispatch=dispatch_request(intent["recovery_key"]),
                      requires_operator_attention=bool(result.get("historical_unresolved_intents")))
        result.pop("unresolved_intent_sha256", None)
    return result


def cancel_before_dispatch(root, now, runs_observation, attempts_directory, attempts_observation,
                           intent_sha256, *, no_dispatch_call_made):
    """Close an intent only when its owning invocation never called the connector.

The explicit caller assertion is a responsibility, not provider proof. A later
run must never use this to clear a lost dispatch response or an unknown outcome.
The freshly executed guard must independently reject the *first* dispatch.
"""
    require(no_dispatch_call_made is True, "cancellation_requires_no_dispatch_call")
    result = first_dispatch(root, now, runs_observation, attempts_directory, attempts_observation, intent_sha256)
    require(result["dispatch"] is None and result["reason"] in CANCEL_REASONS,
            "cancellation_requires_pre_dispatch_suppression")
    records = read_attempts(attempts_directory, attempts_observation, now)
    intent = records[intent_sha256]
    cancellation = validate_record({"format": CANCEL_FORMAT, "repository": REPOSITORY,
        "workflow_id": WORKFLOW, "ref": "main", "recovery_key": intent["recovery_key"],
        "intent_sha256": intent_sha256, "observed_at": health.iso(now), "reason": result["reason"],
        "guard_sha256": digest(result), "no_dispatch_call_made": True,
        **dict.fromkeys(health.AUTHORITY, False)})
    result.update(action="persist_pre_dispatch_cancellation", cancellation=cancellation,
                  requires_operator_attention=False)
    return result


def save_private(record, directory):
    validate_record(record)
    directory = private_directory(directory)
    directory.mkdir(parents=True, exist_ok=True)
    raw = health.canonical(record)
    path = directory / (hashlib.sha256(raw).hexdigest() + SUFFIX)
    if path.exists():
        require(not path.is_symlink() and path.read_bytes() == raw, "immutable_recovery_conflict")
    else:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(raw)
    return path


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--runs", type=Path, required=True)
    parser.add_argument("--attempts-dir", type=Path, required=True)
    parser.add_argument("--attempt-history", type=Path, required=True)
    parser.add_argument("--now", help="Actual UTC timestamp ending Z")
    parser.add_argument("--write-records", type=Path,
                        help="Create-only private local intent/reconciliation files; not provider persistence")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--first-dispatch-intent", help="Final fresh check for a newly persisted intent SHA256; never retry")
    mode.add_argument("--cancel-before-dispatch-intent", help="Close a suppressed intent only if this owning invocation never dispatched")
    parser.add_argument("--confirm-no-dispatch-call", action="store_true",
                        help="Owning caller explicitly confirms it has made no dispatch call for this intent")
    args = parser.parse_args(argv)
    try:
        arguments = (args.root, health.timestamp(args.now) if args.now else health.utcnow(),
                     json.loads(args.runs.read_bytes()), args.attempts_dir,
                     json.loads(args.attempt_history.read_bytes()))
        require(not args.confirm_no_dispatch_call or args.cancel_before_dispatch_intent,
                "cancellation_confirmation_without_intent")
        if args.cancel_before_dispatch_intent:
            result = cancel_before_dispatch(*arguments, args.cancel_before_dispatch_intent,
                                            no_dispatch_call_made=args.confirm_no_dispatch_call)
        elif args.first_dispatch_intent:
            result = first_dispatch(*arguments, args.first_dispatch_intent)
        else:
            result = plan(*arguments)
        if args.write_records is not None:
            values = result["new_reconciliations"] + ([result["intent"]] if result["intent"] else []) + \
                     ([result["cancellation"]] if result.get("cancellation") else [])
            result["local_records"] = [str(save_private(value, args.write_records)) for value in values]
        print(json.dumps(result, sort_keys=True))
        return 2 if result["action"] == "blocked" else 0
    except (RecoveryError, health.HealthError, OSError, TypeError, ValueError) as exc:
        print(json.dumps({"format": "collection-recovery-plan-v1", "action": "blocked",
              "reason": health.safe_code(str(exc), "invalid_recovery_evidence"),
              "requires_operator_attention": True, "dispatch": None, "durable_saved": False,
              **dict.fromkeys(health.AUTHORITY, False)}, sort_keys=True))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

"""Public acquisition health for the existing Food Basics collector.

An acquisition receipt proves only what this invocation observed. It never proves
full flyer review, a successful Git push, private reviewer progress, or delivery.
The wrapper runs the fixed collector once and verifies its emitted immutable
records before describing an acquisition as successful.
"""
from __future__ import annotations

import argparse
from datetime import date, datetime, timedelta, timezone
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from zoneinfo import ZoneInfo


FORMAT = "external-collection-health-v1"
PILOT = "food-basics"
AUTHORITY = (
    "market_verified", "coverage_complete", "quality_authorized",
    "publication_authorized", "gmail_authorized",
)
RECORDS = {
    "source_evidence_ready": ("external-source-evidence", "external-source-evidence-v1"),
    "candidate_ready": ("external-candidates", "external-candidate-batch-v1"),
    "review_packet_ready": ("external-review", "external-review-packet-v1"),
}
OUTCOMES = {"success_changed", "success_no_change", "failed"}
EVENTS = {"schedule", "workflow_dispatch", "push", "pull_request"}
# These failures are about interpreting candidate content, not obtaining the
# independently verified original edition. A repeated full image fetch cannot
# repair them while that edition is still current and fresh.
CANDIDATE_CONTENT_FAILURES = {
    "grid_edition_mismatch", "grid_heading_missing", "grid_heading_unparseable",
    "grid_edition_ambiguous", "grid_conflicting_sections",
    "grid_empty_or_unexpected_count", "grid_excessive_sections",
    "grid_excessive_rows", "grid_markup_depth_exceeded",
}
SHA256 = re.compile(r"[a-f0-9]{64}\Z")
SHA1 = re.compile(r"[a-f0-9]{40}\Z")
PATH = re.compile(
    r"data/(external-source-evidence|external-candidates|external-review)/"
    r"food-basics/(\d{4}-\d{2}-\d{2})_(\d{4}-\d{2}-\d{2})/([a-f0-9]{64})\.json\Z"
)


class HealthError(ValueError):
    """A bounded, public error code; do not embed source bodies or private data."""


def canonical(value):
    return (json.dumps(value, sort_keys=True, ensure_ascii=False, indent=2,
                       allow_nan=False) + "\n").encode("utf-8")


def utcnow():
    return datetime.now(timezone.utc)


def timestamp(value):
    if not isinstance(value, str) or not value.endswith("Z"):
        raise HealthError("invalid_timestamp")
    try:
        parsed = datetime.fromisoformat(value[:-1] + "+00:00")
    except ValueError as exc:
        raise HealthError("invalid_timestamp") from exc
    if parsed.utcoffset() != timedelta(0):
        raise HealthError("invalid_timestamp")
    return parsed


def iso(value):
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise HealthError("timezone_required")
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def edition(value):
    if not isinstance(value, dict) or set(value) != {"starts_on", "ends_on"}:
        raise HealthError("invalid_edition")
    try:
        first, last = (date.fromisoformat(value[k]) for k in ("starts_on", "ends_on"))
    except (TypeError, ValueError) as exc:
        raise HealthError("invalid_edition") from exc
    if first > last:
        raise HealthError("invalid_edition")
    return value


def require_false(value, fields=AUTHORITY):
    if any(value.get(key) is not False for key in fields):
        raise HealthError("unexpected_authority")


def safe_code(value, fallback):
    # Never serialize arbitrary exception text, source bodies, URLs, or stderr.
    return value if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_]{1,80}", value) else fallback


def source_artifacts_module():
    """Load the current adjacent verifier in both package and pinned -I mode."""
    try:
        from . import source_artifacts
    except ImportError:
        spec = importlib.util.spec_from_file_location(
            "grocery_source_artifacts", Path(__file__).resolve().with_name("source_artifacts.py"))
        source_artifacts = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(source_artifacts)
    return source_artifacts


def candidate_source_observation(value, scope, acquisition_interval=None):
    """Validate bounded public source claims; raw headings or diagnostics are forbidden."""
    keys = {"source_id", "url", "sha256", "observed_at", "expected_edition", "sections"}
    if not isinstance(value, dict) or set(value) != keys or \
            value["source_id"] != "weeklyflyer_featured_grid" or \
            value["url"] != "https://www.weeklyflyer.com/food-basics" or \
            not isinstance(value["sha256"], str) or not SHA256.fullmatch(value["sha256"]):
        raise HealthError("invalid_candidate_source_observation")
    if edition(value["expected_edition"]) != scope:
        raise HealthError("candidate_observation_edition_mismatch")
    observed = timestamp(value["observed_at"])
    if acquisition_interval is not None and not acquisition_interval[0] <= observed <= acquisition_interval[1]:
        raise HealthError("candidate_observation_time_mismatch")
    sections = value["sections"]
    if not isinstance(sections, list) or len(sections) > 16:
        raise HealthError("invalid_candidate_source_sections")
    for section in sections:
        if not isinstance(section, dict) or set(section) != {"heading_sha256", "edition", "date_status"} or \
                not isinstance(section["heading_sha256"], str) or \
                not SHA256.fullmatch(section["heading_sha256"]) or \
                section["date_status"] not in {"parsed", "unparseable", "ambiguous"}:
            raise HealthError("invalid_candidate_source_sections")
        if section["date_status"] == "parsed":
            scope_claim = edition(section["edition"])
            if (date.fromisoformat(scope_claim["ends_on"]) - date.fromisoformat(scope_claim["starts_on"])).days > 8:
                raise HealthError("invalid_candidate_source_sections")
        elif section["edition"] is not None:
            raise HealthError("invalid_candidate_source_sections")
    return value


def relative_record(root, value):
    if not isinstance(value, str):
        raise HealthError("invalid_record_path")
    root = root.resolve()
    path = Path(value)
    path = path if path.is_absolute() else root / path
    try:
        relative = path.relative_to(root).as_posix()
    except ValueError as exc:
        raise HealthError("record_outside_root") from exc
    if path.resolve() != root / relative:
        raise HealthError("record_symlink_or_traversal")
    match = PATH.fullmatch(relative)
    if not match:
        raise HealthError("invalid_record_path")
    return relative, path, match


def verified_record(root, event, status, *, require_complete=False, run_identity=None,
                    acquisition_interval=None):
    kind, expected_format = RECORDS[status]
    if type(event.get("new")) is not bool or event.get("gmail_authorized") is not False:
        raise HealthError("invalid_collector_event")
    relative, path, match = relative_record(root, event.get("path"))
    if match[1] != kind:
        raise HealthError("wrong_record_kind")
    try:
        raw = path.read_bytes()
        if len(raw) > 10_000_000 or hashlib.sha256(raw).hexdigest() != match[4]:
            raise HealthError("record_digest_mismatch")
        record = json.loads(raw)
    except (OSError, json.JSONDecodeError) as exc:
        raise HealthError("record_unavailable") from exc
    if not isinstance(record, dict) or record.get("format") != expected_format or record.get("retailer_id") != PILOT:
        raise HealthError("wrong_record_schema")
    scope = edition(record.get("edition"))
    if (scope["starts_on"], scope["ends_on"]) != (match[2], match[3]):
        raise HealthError("record_edition_mismatch")
    require_false(record, ("market_verified", "coverage_complete", "gmail_authorized")
                  if status == "source_evidence_ready" else AUTHORITY)
    if status in ("source_evidence_ready", "candidate_ready"):
        archive = record.get("archive")
        if not isinstance(archive, dict) or any(not isinstance(archive.get(key), str)
                                               for key in ("url", "page_one_url", "page_one_sha256")) or \
                not SHA256.fullmatch(archive["page_one_sha256"]):
            raise HealthError("invalid_source_fingerprint")
    if status == "source_evidence_ready" and "candidate_source_observation" in record:
        candidate_source_observation(record["candidate_source_observation"], scope, acquisition_interval)
    if status == "source_evidence_ready" and "original_pages" in record:
        handoff = record["original_pages"]
        if not isinstance(handoff, dict) or set(handoff) != {"manifest_path", "manifest_sha256"} or \
                not isinstance(handoff["manifest_path"], str) or \
                not isinstance(handoff["manifest_sha256"], str) or \
                not SHA256.fullmatch(handoff["manifest_sha256"]):
            raise HealthError("invalid_source_handoff")
        expected = ("data/external-page-manifests/food-basics/" + scope["starts_on"] + "_" +
                    scope["ends_on"] + "/" + handoff["manifest_sha256"] + ".json")
        if handoff["manifest_path"] != expected:
            raise HealthError("source_handoff_identity_mismatch")
        try:
            source_artifacts = source_artifacts_module()
            manifest = source_artifacts.validate_manifest(root, root / expected)
        except (ValueError, OSError) as exc:
            raise HealthError("invalid_source_handoff") from exc
        if manifest.get("edition") != scope:
            raise HealthError("source_handoff_edition_mismatch")
        if require_complete and not source_artifacts.is_complete_format(manifest["format"]):
            raise HealthError("incomplete_source_handoff")
        if source_artifacts.is_complete_format(manifest["format"]):
            # A new successful heartbeat must not replay another run's complete
            # artifact or re-date old original bytes. Legacy history stays valid.
            if run_identity is not None and (manifest["bundle"]["run_id"], manifest["bundle"]["run_attempt"]) != run_identity:
                raise HealthError("source_handoff_run_mismatch")
            if acquisition_interval is not None:
                started, finished = acquisition_interval
                observed = [manifest["inventory_observed_at"], manifest["recorded_at"]] + [
                    p["acquisition"]["acquired_at"] for p in manifest["pages"]]
                if any(not started <= timestamp(value) <= finished for value in observed):
                    raise HealthError("source_handoff_time_mismatch")
        first_page = manifest["pages"][0]
        if manifest["archive_url"] != record["archive"]["url"] or \
                first_page["source_url"] != record["archive"]["page_one_url"] or \
                (first_page.get("acquisition") or {}).get("content_sha256") != record["archive"]["page_one_sha256"]:
            raise HealthError("source_handoff_fingerprint_mismatch")
    ref = {"path": relative, "sha256": match[4], "new": event["new"]}
    return ref, record


def inspect_output(root, stdout, returncode, *, require_source_artifacts=False,
                   run_identity=None, acquisition_interval=None):
    """Validate actual collector output and bytes. A successful exit alone is insufficient."""
    if not isinstance(stdout, str) or len(stdout) > 1_000_000:
        raise HealthError("invalid_collector_output")
    found = {}
    order = []
    blocked = []
    fallback_codes = []
    for line in stdout.splitlines():
        if not line.strip():
            continue
        try:
            value = json.loads(line)
        except json.JSONDecodeError as exc:
            raise HealthError("invalid_collector_output") from exc
        if not isinstance(value, dict):
            raise HealthError("invalid_collector_output")
        status = value.get("status")
        if status in RECORDS:
            if status in found:
                raise HealthError("duplicate_collector_event")
            found[status] = value
            order.append(status)
        elif status == "syndicated_blocked":
            if value.get("fallback") != "weeklyflyer_featured_grid":
                raise HealthError("unexpected_fallback")
            fallback_codes.append(safe_code(value.get("code"), "source_failure"))
        elif status == "blocked":
            blocked.append(safe_code(value.get("code"), "collector_failure"))
        else:
            raise HealthError("unexpected_collector_event")
    if order != list(RECORDS)[:len(order)]:
        raise HealthError("collector_event_order")
    if returncode == 0 and (blocked or len(found) != len(RECORDS)):
        raise HealthError("missing_success_proof")

    refs = {}
    records = {}
    scope = None
    for status in order:
        refs[status], records[status] = verified_record(
            root, found[status], status, require_complete=require_source_artifacts and returncode == 0,
            run_identity=run_identity, acquisition_interval=acquisition_interval)
        current_scope = records[status]["edition"]
        if scope is not None and current_scope != scope:
            raise HealthError("inconsistent_editions")
        scope = current_scope
    if returncode == 0 and require_source_artifacts and \
            "original_pages" not in records.get("source_evidence_ready", {}):
        raise HealthError("missing_source_handoff")
    if "candidate_ready" in records:
        candidate = records["candidate_ready"]
        source = records["source_evidence_ready"]
        if not isinstance(candidate.get("offers"), list) or not candidate["offers"] or \
                type(found["candidate_ready"].get("offers")) is not int or \
                found["candidate_ready"]["offers"] != len(candidate["offers"]):
            raise HealthError("candidate_count_mismatch")
        for key in ("url", "page_one_url", "page_one_sha256"):
            if not source.get("archive", {}).get(key) or \
                    source["archive"][key] != candidate.get("archive", {}).get(key):
                raise HealthError("candidate_source_mismatch")
        if not SHA256.fullmatch(source["archive"]["page_one_sha256"]):
            raise HealthError("invalid_source_fingerprint")
        refs["candidate_ready"]["rows"] = len(candidate["offers"])
    if "review_packet_ready" in records:
        packet = records["review_packet_ready"]
        candidate_ref = refs["candidate_ready"]
        if packet.get("candidate_path") != candidate_ref["path"] or \
                packet.get("candidate_sha256") != candidate_ref["sha256"] or \
                packet.get("candidate_rows") != candidate_ref["rows"]:
            raise HealthError("packet_candidate_mismatch")
    return {
        "edition": scope,
        "source_evidence": refs.get("source_evidence_ready"),
        "candidate": refs.get("candidate_ready"),
        "review_packet": refs.get("review_packet_ready"),
        "fallback_codes": sorted(set(fallback_codes)),
        "failure_code": blocked[-1] if blocked else None,
    }


def validate_receipt(receipt, now=None):
    keys = {
        "format", "retailer_id", "run_id", "run_attempt", "trigger", "source_commit",
        "acquisition_started_at", "acquisition_finished_at", "outcome", "collector_exit_code",
        "failure_code", "edition", "source_evidence", "candidate", "review_packet",
        "fallback_codes", "repository_persistence", *AUTHORITY,
    }
    if not isinstance(receipt, dict) or set(receipt) != keys or \
            receipt.get("format") != FORMAT or receipt.get("retailer_id") != PILOT:
        raise HealthError("invalid_health_schema")
    if not isinstance(receipt["run_id"], str) or not re.fullmatch(r"[1-9][0-9]{0,24}", receipt["run_id"]):
        raise HealthError("invalid_public_run_id")
    if type(receipt["run_attempt"]) is not int or receipt["run_attempt"] < 1:
        raise HealthError("invalid_run_attempt")
    if receipt["trigger"] not in EVENTS or not isinstance(receipt["source_commit"], str) or \
            not SHA1.fullmatch(receipt["source_commit"]):
        raise HealthError("invalid_public_run_metadata")
    started = timestamp(receipt["acquisition_started_at"])
    finished = timestamp(receipt["acquisition_finished_at"])
    if finished < started:
        raise HealthError("inconsistent_timestamps")
    if now is not None and finished > now.astimezone(timezone.utc) + timedelta(minutes=5):
        raise HealthError("future_acquisition_timestamp")
    if receipt["outcome"] not in OUTCOMES or type(receipt["collector_exit_code"]) is not int:
        raise HealthError("invalid_acquisition_outcome")
    if receipt["repository_persistence"] != "not_confirmed_by_acquisition":
        raise HealthError("unsupported_persistence_claim")
    require_false(receipt)
    if not isinstance(receipt["fallback_codes"], list) or \
            any(safe_code(code, None) is None for code in receipt["fallback_codes"]):
        raise HealthError("invalid_failure_code")
    if receipt["failure_code"] is not None and safe_code(receipt["failure_code"], None) is None:
        raise HealthError("invalid_failure_code")
    if receipt["edition"] is not None:
        edition(receipt["edition"])
    for field, kind in (("source_evidence", "external-source-evidence"),
                        ("candidate", "external-candidates"), ("review_packet", "external-review")):
        ref = receipt[field]
        if ref is None:
            continue
        expected = {"path", "sha256", "new"} | ({"rows"} if field == "candidate" else set())
        if not isinstance(ref, dict) or set(ref) != expected or type(ref["new"]) is not bool or \
                not isinstance(ref["path"], str):
            raise HealthError("invalid_health_reference")
        match = PATH.fullmatch(ref["path"])
        if not match or match[1] != kind or match[4] != ref["sha256"] or receipt["edition"] != \
                {"starts_on": match[2], "ends_on": match[3]}:
            raise HealthError("invalid_health_reference")
        if field == "candidate" and (type(ref["rows"]) is not int or ref["rows"] < 1):
            raise HealthError("invalid_candidate_count")
    success = receipt["outcome"] != "failed"
    if success:
        if receipt["collector_exit_code"] != 0 or receipt["failure_code"] is not None or \
                any(receipt[key] is None for key in ("edition", "source_evidence", "candidate", "review_packet")):
            raise HealthError("missing_success_proof")
        changed = any(receipt[key]["new"] for key in ("source_evidence", "candidate", "review_packet"))
        if receipt["outcome"] != ("success_changed" if changed else "success_no_change"):
            raise HealthError("inconsistent_change_status")
    elif receipt["failure_code"] is None:
        raise HealthError("missing_failure_code")
    return receipt


def read_receipt(path, now=None):
    if path.is_symlink():
        raise HealthError("health_symlink")
    raw = path.read_bytes()
    if len(raw) > 64_000:
        raise HealthError("health_receipt_too_large")
    if not SHA256.fullmatch(path.stem) or hashlib.sha256(raw).hexdigest() != path.stem:
        raise HealthError("health_digest_mismatch")
    try:
        receipt = validate_receipt(json.loads(raw), now)
    except json.JSONDecodeError as exc:
        raise HealthError("invalid_health_json") from exc
    if path.parent.name != receipt["acquisition_finished_at"][:10]:
        raise HealthError("health_date_mismatch")
    return receipt


def health_records(root, now=None):
    directory = root / "data" / "external-health" / PILOT
    receipts = []
    identities = {}
    for path in sorted(directory.glob("*/*.json")):
        if path.resolve() != root.resolve() / path.relative_to(root):
            raise HealthError("health_symlink_or_traversal")
        receipt = read_receipt(path, now)
        identity = (receipt["run_id"], receipt["run_attempt"])
        if identity in identities and identities[identity] != receipt:
            raise HealthError("conflicting_run_receipts")
        identities[identity] = receipt
        receipts.append((path, receipt))
    return receipts


def verify_success_references(root, receipt):
    """A saved heartbeat cannot stand in for missing or corrupted acquisition records."""
    events = []
    for field, status in (("source_evidence", "source_evidence_ready"),
                          ("candidate", "candidate_ready"), ("review_packet", "review_packet_ready")):
        ref = receipt[field]
        event = {"status": status, "path": ref["path"], "new": ref["new"], "gmail_authorized": False}
        if field == "candidate":
            event["offers"] = ref["rows"]
        events.append(event)
    inspect_output(root, "\n".join(json.dumps(value) for value in events), 0,
                   run_identity=(receipt["run_id"], receipt["run_attempt"]),
                   acquisition_interval=(timestamp(receipt["acquisition_started_at"]),
                                         timestamp(receipt["acquisition_finished_at"])))


def verify_attempt_references(root, receipt):
    """Also verify retained stage proofs from a failed attempt, without promoting it."""
    events = []
    missing = False
    for field, status in (("source_evidence", "source_evidence_ready"),
                          ("candidate", "candidate_ready"), ("review_packet", "review_packet_ready")):
        ref = receipt[field]
        if ref is None:
            missing = True
            continue
        if missing:
            raise HealthError("incomplete_stage_reference_chain")
        event = {"status": status, "path": ref["path"], "new": ref["new"], "gmail_authorized": False}
        if field == "candidate":
            event["offers"] = ref["rows"]
        events.append(event)
    if receipt["outcome"] == "failed":
        events.append({"status": "blocked", "code": receipt["failure_code"], "gmail_authorized": False})
    inspect_output(root, "\n".join(json.dumps(value) for value in events),
                   2 if receipt["outcome"] == "failed" else 0,
                   run_identity=(receipt["run_id"], receipt["run_attempt"]),
                   acquisition_interval=(timestamp(receipt["acquisition_started_at"]),
                                         timestamp(receipt["acquisition_finished_at"])))


def component_assessment(root, records, now, max_age_seconds):
    """Report independent source retrieval; actual artifact download is still required.

    Receipt and manifest metadata can establish which complete edition was
    acquired by a particular invocation. They cannot prove that its remote ZIP
    is currently downloadable, that anyone read its pages, or that local scope
    and downstream quality have been verified.
    """
    complete = []
    latest_source = None
    latest_path, latest = records[-1] if records else (None, None)
    for health_path, receipt in records:
        ref = receipt["source_evidence"]
        if ref is None:
            continue
        event = {"path": ref["path"], "new": ref["new"], "gmail_authorized": False}
        _, source = verified_record(
            root, event, "source_evidence_ready",
            run_identity=(receipt["run_id"], receipt["run_attempt"]),
            acquisition_interval=(timestamp(receipt["acquisition_started_at"]),
                                  timestamp(receipt["acquisition_finished_at"])))
        if receipt is latest:
            latest_source = source
        handoff = source.get("original_pages")
        if handoff is None:
            continue
        artifacts = source_artifacts_module()
        manifest = artifacts.validate_manifest(root, root / handoff["manifest_path"])
        if not artifacts.is_complete_format(manifest["format"]):
            continue  # Historical partial bundles remain readable, never complete.
        acquired = min(timestamp(page["acquisition"]["acquired_at"]) for page in manifest["pages"])
        complete.append((acquired, health_path, receipt, source, manifest))

    original = {
        "status": "missing", "freshness": "missing", "edition": None,
        "edition_status": "unknown", "acquired_at": None, "age_seconds": None,
        "page_count": None, "health_receipt_path": None, "source_evidence": None,
        "manifest": None, "run_id": None, "run_attempt": None,
        "artifact_verification": "independent_download_required",
    }
    if complete:
        acquired, path, receipt, source, manifest = max(
            complete, key=lambda row: (row[0], timestamp(row[2]["acquisition_finished_at"]), int(row[2]["run_id"])))
        scope = receipt["edition"]
        today = now.astimezone(ZoneInfo("America/Toronto")).date().isoformat()
        current = "current" if scope["starts_on"] <= today <= scope["ends_on"] else \
                  "expired" if today > scope["ends_on"] else "future"
        age = max(0, int((now - acquired).total_seconds()))
        original.update(status="complete", freshness="fresh" if age <= max_age_seconds else "stale",
                        edition=scope, edition_status=current, acquired_at=iso(acquired), age_seconds=age,
                        page_count=manifest["page_count"], health_receipt_path=path.relative_to(root).as_posix(),
                        source_evidence=receipt["source_evidence"], manifest=source["original_pages"],
                        run_id=receipt["run_id"], run_attempt=receipt["run_attempt"])

    if latest is not None:
        # A failed run can contain valid candidates or a valid packet before a
        # later failure. Verify the entire retained reference chain first.
        verify_attempt_references(root, latest)
    candidate = {
        "status": "available" if latest and latest["candidate"] is not None else
                  "blocked" if latest and latest["source_evidence"] is not None else "not_reached",
        "edition": latest["edition"] if latest else None,
        "evidence": latest["candidate"] if latest else None,
        "failure_code": latest["failure_code"] if latest and latest["candidate"] is None else None,
        "source_observation": latest_source.get("candidate_source_observation") if latest_source else None,
    }
    packet = {
        "status": "available" if latest and latest["review_packet"] is not None else "not_produced",
        "edition": latest["edition"] if latest else None,
        "evidence": latest["review_packet"] if latest else None,
    }
    candidate_only = bool(
        latest and latest["outcome"] == "failed" and latest["failure_code"] in CANDIDATE_CONTENT_FAILURES and
        latest["candidate"] is None and original["status"] == "complete" and
        original["freshness"] == "fresh" and original["edition_status"] == "current" and
        original["health_receipt_path"] == latest_path.relative_to(root).as_posix())
    return {"original_source": original, "candidate_enrichment": candidate, "review_packet": packet}, candidate_only


def persist_receipt(root, receipt):
    validate_receipt(receipt)
    for path, previous in health_records(root):
        if (previous["run_id"], previous["run_attempt"]) == (receipt["run_id"], receipt["run_attempt"]):
            if previous != receipt:
                raise HealthError("conflicting_run_receipts")
            return path
    raw = canonical(receipt)
    directory = root / "data" / "external-health" / PILOT / receipt["acquisition_finished_at"][:10]
    if directory.resolve() != root.resolve() / directory.relative_to(root):
        raise HealthError("health_symlink_or_traversal")
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / (hashlib.sha256(raw).hexdigest() + ".json")
    with path.open("xb") as output:
        output.write(raw)
    return path


def collect(root, run_id, run_attempt, trigger, source_commit, *, runner=subprocess.run, clock=utcnow,
            require_source_artifacts=False):
    """Run the fixed collector exactly once. Tests inject an offline runner explicitly."""
    root = root.resolve()
    started = clock()
    receipt = {
        "format": FORMAT, "retailer_id": PILOT, "run_id": run_id, "run_attempt": run_attempt,
        "trigger": trigger, "source_commit": source_commit,
        "acquisition_started_at": iso(started), "acquisition_finished_at": iso(started),
        "outcome": "failed", "collector_exit_code": 2, "failure_code": "collector_not_started",
        "edition": None, "source_evidence": None, "candidate": None, "review_packet": None,
        "fallback_codes": [], "repository_persistence": "not_confirmed_by_acquisition",
        **dict.fromkeys(AUTHORITY, False),
    }
    validate_receipt(receipt)
    finished = None
    try:
        command = [sys.executable, "-m", "grocery_flyer_watch.external_collect", "--root", str(root)]
        if require_source_artifacts:
            command.append("--require-source-artifacts")
        process = runner(
            command,
            cwd=root, capture_output=True, text=True, timeout=360, check=False,
        )
        finished = clock()
        receipt["collector_exit_code"] = process.returncode
        proof = inspect_output(root, process.stdout, process.returncode,
                               require_source_artifacts=require_source_artifacts,
                               run_identity=(run_id, run_attempt), acquisition_interval=(started, finished))
        receipt.update(proof)
        if process.returncode == 0:
            changed = any(proof[key]["new"] for key in ("source_evidence", "candidate", "review_packet"))
            receipt["outcome"] = "success_changed" if changed else "success_no_change"
            receipt["failure_code"] = None
        else:
            receipt["failure_code"] = proof["failure_code"] or "collector_nonzero_exit"
    except subprocess.TimeoutExpired:
        receipt["collector_exit_code"] = 124
        receipt["failure_code"] = "collector_timeout"
    except OSError:
        receipt["failure_code"] = "collector_start_failed"
    except HealthError as exc:
        receipt["failure_code"] = safe_code(str(exc), "invalid_acquisition_proof")
    receipt["acquisition_finished_at"] = iso(finished if finished is not None else clock())
    validate_receipt(receipt)
    path = persist_receipt(root, receipt)
    exit_code = 0 if receipt["outcome"] != "failed" else (receipt["collector_exit_code"] or 2)
    return receipt, path, exit_code if exit_code >= 0 else 2


def assess(root, now, max_age_seconds=7200):
    """Assess collection only. Caller separately verifies remote persistence/reviewer progress."""
    if type(max_age_seconds) is not int or max_age_seconds <= 0:
        raise HealthError("invalid_freshness_threshold")
    records = health_records(root, now)
    records.sort(key=lambda row: (timestamp(row[1]["acquisition_finished_at"]),
                                  int(row[1]["run_id"]), row[1]["run_attempt"]))
    latest = records[-1] if records else None
    successes = [row for row in records if row[1]["outcome"] != "failed"]
    success = successes[-1] if successes else None
    if success:
        verify_success_references(root, success[1])
    age = max(0, int((now - timestamp(success[1]["acquisition_finished_at"])).total_seconds())) if success else None
    freshness = "missing" if age is None else "stale" if age > max_age_seconds else "fresh"
    components, candidate_only_failure = component_assessment(root, records, now, max_age_seconds)
    return {
        "format": "external-collection-health-assessment-v1", "retailer_id": PILOT,
        "checked_at": iso(now), "freshness": freshness, "max_age_seconds": max_age_seconds,
        "last_successful_acquisition_at": success[1]["acquisition_finished_at"] if success else None,
        "age_seconds": age, "latest_outcome": latest[1]["outcome"] if latest else None,
        "latest_failure_code": latest[1]["failure_code"] if latest else None,
        "latest_receipt_path": latest[0].relative_to(root).as_posix() if latest else None,
        "collection_healthy": freshness == "fresh" and latest is not None and latest[1]["outcome"] != "failed",
        "components": components, "candidate_only_failure": candidate_only_failure,
        "repository_persistence": "not_verified_by_this_command",
        "reviewer_progress": "not_assessed", **dict.fromkeys(AUTHORITY, False),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("collect")
    run.add_argument("--root", type=Path, default=Path("."))
    run.add_argument("--run-id", default=os.environ.get("GITHUB_RUN_ID"))
    run.add_argument("--run-attempt", type=int, default=int(os.environ.get("GITHUB_RUN_ATTEMPT", "1")))
    run.add_argument("--trigger", default=os.environ.get("GITHUB_EVENT_NAME"))
    run.add_argument("--source-commit", default=os.environ.get("GITHUB_SHA"))
    run.add_argument("--require-source-artifacts", action="store_true",
                     help="Require the real Actions original-page artifact handoff")
    run.add_argument("--output", type=Path, required=True, help="Public acquisition receipt for artifact upload")
    status = sub.add_parser("assess")
    status.add_argument("--root", type=Path, default=Path("."))
    status.add_argument("--now", help="Explicit UTC timestamp for reproducible read-only assessment")
    status.add_argument("--max-age-seconds", type=int, default=7200)
    args = parser.parse_args(argv)
    try:
        if args.command == "assess":
            result = assess(args.root.resolve(), timestamp(args.now) if args.now else utcnow(), args.max_age_seconds)
            print(json.dumps(result, sort_keys=True))
            return 0 if result["collection_healthy"] else 2
        receipt, path, code = collect(args.root, args.run_id, args.run_attempt, args.trigger, args.source_commit,
                                      require_source_artifacts=args.require_source_artifacts)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_bytes(canonical(receipt))
        print(json.dumps({"status": "collection_health_saved_locally", "path": str(path),
                          "outcome": receipt["outcome"], "failure_code": receipt["failure_code"],
                          "repository_persistence": receipt["repository_persistence"],
                          "gmail_authorized": False}, sort_keys=True))
        return code
    except (HealthError, OSError, ValueError, TypeError) as exc:
        print(json.dumps({"status": "collection_health_failed", "code": safe_code(str(exc), type(exc).__name__),
                          "gmail_authorized": False}, sort_keys=True))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

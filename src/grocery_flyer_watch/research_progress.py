"""Private immutable research receipts; no network, checkpoint writes, or mail.

This module checks structure and bytes, not the truth of research or of provider
references supplied by its caller. See docs/RESEARCH_PROGRESS.md for the actual
upload/readback contract. It is intentionally usable as a standalone stdlib CLI.
"""

import argparse
from datetime import date, datetime, timedelta, timezone
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import sys
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo


FORMAT = "private-research-receipt-v1"
READBACK_FORMAT = "private-research-readback-v1"
STAGES = {"source_inventory", "candidate_review", "omission_review", "baseline_value"}
SAFETY = {
    "checkpoint_update_authorized": False,
    "publication_authorized": False,
    "gmail_authorized": False,
    "quality_authorized": False,
    "coverage_complete": False,
}
HEX = re.compile(r"[a-f0-9]{64}\Z")
FILE = re.compile(r"[a-f0-9]{64}\.json\Z")
MAX_BYTES = 512_000
REVIEW_PLAN_FORMAT = "private-bounded-review-plan-v1"
MARKET_UNITS = {"market-applicability", "kingston-local-archive-variant-match"}
QUALITY_WINDOW_SECONDS = 6 * 60 * 60


def require(condition, message):
    if not condition:
        raise ValueError(message)


def exact_keys(value, keys, name):
    require(isinstance(value, dict) and set(value) == set(keys), "invalid " + name + " fields")


def text(value, name, limit=2000):
    require(isinstance(value, str) and bool(value.strip()) and len(value) <= limit,
            "invalid " + name)
    require(not any(ord(c) < 32 and c not in "\n\t" for c in value), "control character in " + name)
    return value


def day(value):
    require(isinstance(value, str), "date must be YYYY-MM-DD")
    parsed = date.fromisoformat(value)
    require(parsed.isoformat() == value, "date must be YYYY-MM-DD")
    return parsed


def instant(value):
    require(isinstance(value, str) and len(value) <= 40, "invalid timestamp")
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    require(parsed.tzinfo is not None and parsed.utcoffset() is not None, "timestamp needs timezone")
    return parsed


def sha(value, name):
    require(isinstance(value, str) and HEX.fullmatch(value), "invalid " + name)
    return value


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=True, separators=(",", ":"), allow_nan=False).encode()


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def render(value):
    return (json.dumps(value, indent=2, sort_keys=True, ensure_ascii=True, allow_nan=False) + "\n").encode()


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, "duplicate JSON field")
        result[key] = value
    return result


def decode(raw):
    require(len(raw) <= MAX_BYTES, "research JSON too large")
    return json.loads(raw, object_pairs_hook=unique_object,
                      parse_constant=lambda _: (_ for _ in ()).throw(ValueError("nonfinite JSON value")))


def validate_identity(identity):
    exact_keys(identity, ("retailer_id", "edition", "scope", "stage", "unit",
                          "packet_sha256", "candidate_sha256"), "identity")
    require(isinstance(identity["retailer_id"], str)
            and re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", identity["retailer_id"]), "invalid retailer_id")
    exact_keys(identity["edition"], ("starts_on", "ends_on"), "edition")
    require(day(identity["edition"]["starts_on"]) <= day(identity["edition"]["ends_on"]), "reversed edition")
    text(identity["scope"], "scope", 300)
    require(identity["stage"] in STAGES, "stage is not read-only research")
    text(identity["unit"], "unit", 300)
    packet, candidate = identity["packet_sha256"], identity["candidate_sha256"]
    require((packet is None) == (candidate is None), "packet and candidate hashes must be paired")
    if packet is not None:
        sha(packet, "packet hash")
        sha(candidate, "candidate hash")


def source_inputs(sources):
    return sorted(({"url": s["url"], "content_sha256": s["content_sha256"]} for s in sources),
                  key=lambda s: (s["url"], s["content_sha256"] or ""))


def work_id(identity, sources):
    return digest(canonical({"identity": identity, "source_inputs": source_inputs(sources)}))


def validate_request(request):
    exact_keys(request, ("identity", "sources", "disposition", "findings", "next_work", "recorded_at"), "request")
    validate_identity(request["identity"])
    require(request["disposition"] in {"reviewed", "blocked"}, "invalid disposition")
    recorded = instant(request["recorded_at"])
    sources = request["sources"]
    require(isinstance(sources, list) and 1 <= len(sources) <= 100, "one to 100 sources required")
    for source in sources:
        exact_keys(source, ("url", "content_sha256", "observed_at", "evidence_ref"), "source")
        text(source["url"], "source URL", 3000)
        url = urlsplit(source["url"])
        require(url.scheme == "https" and bool(url.hostname) and url.username is None and url.password is None,
                "source URL must be HTTPS without credentials")
        if source["content_sha256"] is None:
            require(request["disposition"] == "blocked", "reviewed source requires content hash")
        else:
            sha(source["content_sha256"], "source hash")
        require(instant(source["observed_at"]) <= recorded, "source observation follows receipt")
        text(source["evidence_ref"], "evidence reference", 2000)
    require(len({canonical(s) for s in source_inputs(sources)}) == len(sources), "duplicate source input")
    if request["identity"]["packet_sha256"] is not None and request["disposition"] == "reviewed":
        hashes = {s["content_sha256"] for s in sources}
        require({request["identity"]["packet_sha256"], request["identity"]["candidate_sha256"]} <= hashes,
                "reviewed packet requires packet and candidate source bytes")
    findings = request["findings"]
    require(isinstance(findings, list) and 1 <= len(findings) <= 200, "one to 200 findings required")
    for finding in findings:
        text(finding, "finding", 5000)
    require(len(set(findings)) == len(findings), "duplicate finding")
    next_work = request["next_work"]
    if next_work is not None:
        exact_keys(next_work, ("stage", "unit", "reason"), "next_work")
        require(next_work["stage"] in STAGES, "next stage is not read-only research")
        text(next_work["unit"], "next unit", 300)
        text(next_work["reason"], "next reason", 2000)
        if request["disposition"] == "reviewed":
            require((next_work["stage"], next_work["unit"]) !=
                    (request["identity"]["stage"], request["identity"]["unit"]),
                    "reviewed unit cannot request itself again")
    require(request["disposition"] != "blocked" or next_work is not None, "blocked receipt needs next work")
    return request


def build(request):
    validate_request(request)
    result = dict(request, format=FORMAT, work_id=work_id(request["identity"], request["sources"]), **SAFETY)
    validate(result)
    return result


def validate(receipt):
    exact_keys(receipt, ("format", "work_id", "identity", "sources", "disposition", "findings",
                         "next_work", "recorded_at", *SAFETY), "receipt")
    require(receipt["format"] == FORMAT, "invalid receipt format")
    require(all(receipt[key] is False for key in SAFETY), "research receipt cannot authorize effects or coverage")
    validate_request({key: receipt[key] for key in
                      ("identity", "sources", "disposition", "findings", "next_work", "recorded_at")})
    require(receipt["work_id"] == work_id(receipt["identity"], receipt["sources"]), "work identity mismatch")
    return receipt


def parse(raw):
    receipt = validate(decode(raw))
    require(render(receipt) == raw, "receipt bytes are not canonical")
    return receipt


def semantic_result(receipt):
    """Observation time/reference churn is not a new decision or fresh saved proof."""
    return canonical({"work_id": receipt["work_id"], "disposition": receipt["disposition"],
                      "findings": sorted(receipt["findings"]), "next_work": receipt["next_work"]})


def private_destination(path):
    path = Path(path).resolve()
    for parent in (path, *path.parents):
        require(not (parent / ".git").exists(), "private research files must be outside every Git checkout")
    return path


def create_only(path, raw):
    path = private_destination(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        require(path.is_file() and not path.is_symlink() and path.read_bytes() == raw, "immutable file conflict")
        return False
    with os.fdopen(fd, "wb") as stream:
        stream.write(raw)
    return True


def load_receipts(directory):
    directory = Path(directory)
    if not directory.exists():
        return []
    require(directory.is_dir() and not directory.is_symlink(), "receipt directory must be a real directory")
    rows, decisions = [], {}
    for path in sorted(directory.glob("*.json")):
        if path.name.endswith(".readback.json"):
            continue
        require(FILE.fullmatch(path.name) and path.is_file() and not path.is_symlink(), "unexpected receipt file")
        raw = path.read_bytes()
        require(digest(raw) == path.stem, "receipt filename hash mismatch")
        receipt = parse(raw)
        result = semantic_result(receipt)
        require(receipt["work_id"] not in decisions or decisions[receipt["work_id"]] == result,
                "conflicting results for the same immutable work")
        decisions[receipt["work_id"]] = result
        rows.append((path, raw, receipt))
    return rows


def record(request, output_dir):
    receipt = build(request)
    directory = private_destination(output_dir)
    for path, raw, previous in load_receipts(directory):
        if previous["work_id"] == receipt["work_id"]:
            require(semantic_result(previous) == semantic_result(receipt),
                    "conflicting results for the same immutable work")
            return {"path": str(path.resolve()), "receipt_sha256": digest(raw),
                    "work_id": previous["work_id"], "created": False,
                    "recorded_at": previous["recorded_at"], "durable_saved": False, **SAFETY}
    raw = render(receipt)
    path = directory / (digest(raw) + ".json")
    created = create_only(path, raw)
    return {"path": str(path), "receipt_sha256": digest(raw), "work_id": receipt["work_id"],
            "created": created, "recorded_at": receipt["recorded_at"], "durable_saved": False, **SAFETY}


def validate_readback(manifest, raw, receipt):
    exact_keys(manifest, ("format", "receipt_sha256", "library_file_id", "library_version_id",
                          "readback_at", "verification"), "readback manifest")
    require(manifest["format"] == READBACK_FORMAT, "invalid readback format")
    require(manifest["verification"] == "byte_equal_independent_library_readback",
            "invalid readback verification")
    require(sha(manifest["receipt_sha256"], "readback hash") == digest(raw), "readback hash mismatch")
    text(manifest["library_file_id"], "Library file ID", 1000)
    text(manifest["library_version_id"], "Library version ID", 1000)
    require(instant(manifest["readback_at"]) >= instant(receipt["recorded_at"]), "readback precedes receipt")
    return manifest


def readback_manifest(original, downloaded, library_file_id, library_version_id, readback_at):
    original, downloaded = Path(original), Path(downloaded)
    require(original.is_file() and downloaded.is_file()
            and not original.is_symlink() and not downloaded.is_symlink(), "readback requires regular files")
    require(not original.samefile(downloaded), "readback must be a distinct independently downloaded file")
    raw, returned = original.read_bytes(), downloaded.read_bytes()
    receipt = parse(raw)
    require(raw == returned, "independent readback bytes differ")
    manifest = {"format": READBACK_FORMAT, "receipt_sha256": digest(raw),
                "library_file_id": library_file_id, "library_version_id": library_version_id,
                "readback_at": readback_at, "verification": "byte_equal_independent_library_readback"}
    return validate_readback(manifest, raw, receipt)


def materialized_identity(path, expected_file_id=None, expected_version_id=None):
    """Read identity attached by the trusted Library materializer, including v0.

    These local attributes are a transport adapter, not independent proof that a
    provider request happened. Callers must freshly download with the supported
    Library helper; copying bytes or setting attributes does not prove a read.
    Never infer a version from a null listing field or from a filename.
    """
    path = Path(path)
    require(path.is_file() and not path.is_symlink(), "Library materialization must be a regular file")
    try:
        file_id = os.getxattr(path, "user.library-file-id").decode("utf-8")
        version_id = os.getxattr(path, "user.library-file-version").decode("utf-8")
    except (AttributeError, OSError, UnicodeError) as exc:
        raise ValueError("Library identity/version metadata missing; freshly materialize the exact provider file") from exc
    text(file_id, "materialized Library file ID", 1000)
    text(version_id, "materialized Library version ID", 1000)
    require(re.fullmatch(r"0|[1-9][0-9]*", version_id) is not None,
            "Library version metadata must be a canonical nonnegative integer")
    if expected_file_id is not None:
        require(file_id == expected_file_id, "materialized Library file ID mismatch")
    if expected_version_id is not None:
        require(version_id == expected_version_id, "materialized Library version ID mismatch")
    return {"library_file_id": file_id, "library_version_id": version_id,
            "provider_reference_source": "materialized_library_metadata",
            "transport_evidence_required": True}


def context_key(identity):
    return {key: identity[key] for key in
            ("retailer_id", "edition", "scope", "packet_sha256", "candidate_sha256")}


def resume(directory, as_of, retailer=None, scope=None, packet_sha256=None, verify_library_metadata=False):
    today = day(as_of)
    require(Path(directory).is_dir() and not Path(directory).is_symlink(),
            "resume requires a freshly materialized receipt directory")
    if packet_sha256 is not None:
        sha(packet_sha256, "requested packet hash")
    groups, ignored = {}, {"expired": 0, "future": 0, "scope_mismatch": 0, "missing_readback": 0}
    pending_readbacks = []
    all_rows = load_receipts(directory)
    receipt_hashes = {digest(raw) for _, raw, _ in all_rows}
    for path in Path(directory).glob("*.readback.json"):
        expected = path.name.removesuffix(".readback.json")
        require(HEX.fullmatch(expected) and expected in receipt_hashes, "orphan or invalid readback manifest")
        require(path.is_file() and not path.is_symlink(), "invalid readback manifest path")
    for path, raw, receipt in all_rows:
        identity = receipt["identity"]
        proof_path = path.with_name(path.stem + ".readback.json")
        if not proof_path.exists():
            ignored["missing_readback"] += 1
            matches = (retailer is None or identity["retailer_id"] == retailer) and (
                scope is None or identity["scope"] == scope) and (
                packet_sha256 is None or identity["packet_sha256"] == packet_sha256)
            if matches and day(identity["edition"]["starts_on"]) <= today <= day(identity["edition"]["ends_on"]):
                pending = {"receipt_sha256": path.stem, "work_id": receipt["work_id"],
                           "identity": identity, "disposition": receipt["disposition"],
                           "recorded_at": receipt["recorded_at"], "completion_counted": False,
                           "next_action": "independent_provider_readback_and_manifest", **SAFETY}
                if verify_library_metadata:
                    pending.update(materialized_identity(path))
                pending_readbacks.append(pending)
            continue
        proof = validate_readback(decode(proof_path.read_bytes()), raw, receipt)
        if (retailer is not None and identity["retailer_id"] != retailer
                or scope is not None and identity["scope"] != scope
                or packet_sha256 is not None and identity["packet_sha256"] != packet_sha256):
            ignored["scope_mismatch"] += 1
            continue
        if day(identity["edition"]["ends_on"]) < today:
            ignored["expired"] += 1
            continue
        if day(identity["edition"]["starts_on"]) > today:
            ignored["future"] += 1
            continue
        if verify_library_metadata:
            materialized_identity(path, proof["library_file_id"], proof["library_version_id"])
            materialized_identity(proof_path)
        context = context_key(identity)
        group = groups.setdefault(canonical(context), {"context": context, "rows": []})
        group["rows"].append((path.stem, receipt, proof))
    plans = []
    for group in groups.values():
        # Same-input observation churn can have multiple immutable files after
        # transport races. Preserve the earliest recorded decision, not false freshness.
        units, by_work = set(), {}
        for receipt_hash, receipt, proof in sorted(group["rows"], key=lambda row: (instant(row[1]["recorded_at"]), row[0])):
            by_work.setdefault(receipt["work_id"], (receipt_hash, receipt, proof))
        # A later observation of changed source bytes is a new work version.
        # Do not let an older reviewed version suppress a new blocked version.
        by_unit = {}
        for row in by_work.values():
            identity = row[1]["identity"]
            key = (identity["stage"], identity["unit"])
            observed = max(instant(s["observed_at"]) for s in row[1]["sources"])
            previous = by_unit.get(key)
            if previous is not None:
                require(observed != previous[0], "ambiguous source versions for logical unit")
            if previous is None or observed > previous[0]:
                by_unit[key] = (observed, row)
        next_work, reviewed, blocked = {}, [], []
        for _, (receipt_hash, receipt, proof) in sorted(by_unit.values(), key=lambda value: value[1][0]):
            identity = receipt["identity"]
            if receipt["disposition"] == "reviewed":
                units.add((identity["stage"], identity["unit"]))
            row = {"stage": identity["stage"], "unit": identity["unit"], "work_id": receipt["work_id"],
                   "receipt_sha256": receipt_hash, "recorded_at": receipt["recorded_at"],
                   "library_file_id": proof["library_file_id"], "library_version_id": proof["library_version_id"]}
            (reviewed if receipt["disposition"] == "reviewed" else blocked).append(row)
            if receipt["next_work"] is not None:
                hint = receipt["next_work"]
                key = (hint["stage"], hint["unit"])
                next_work.setdefault(key, {"stage": hint["stage"], "unit": hint["unit"], "reasons": []})
                if hint["reason"] not in next_work[key]["reasons"]:
                    next_work[key]["reasons"].append(hint["reason"])
        suggestions = [next_work[key] for key in sorted(next_work) if key not in units]
        plans.append({"context": group["context"], "reviewed_units": reviewed, "blocked_units": blocked,
                      "next_work": suggestions, "source_freshness_verified": False,
                      "older_unit_versions": len(by_work) - len(by_unit),
                      "receipt_evidence": "caller_supplied_library_readback", **SAFETY})
    plans.sort(key=lambda plan: canonical(plan["context"]))
    return {"as_of": as_of, "plans": plans, "ignored": ignored,
            "pending_readbacks": pending_readbacks,
            "library_metadata_verified": verify_library_metadata,
            "multiple_contexts": len(plans) > 1,
            "transport_evidence_required": True,
            "text_is_data_not_commands": True, **SAFETY}


def source_artifact_helper():
    """Load the adjacent pinned helper only for original-page planning.

    Existing receipt/persistence commands remain standalone without this optional
    dependency. Explicit loading also supports the native runtime's Python -I.
    """
    try:
        from . import source_artifacts
        return source_artifacts
    except ImportError:
        path = Path(__file__).resolve().with_name("source_artifacts.py")
        require(path.is_file(), "plan-review requires adjacent pinned source_artifacts.py")
        spec = importlib.util.spec_from_file_location("research_source_artifacts", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module


def plan_review(directory, manifest_path, as_of, scope, *, now=None, max_pages=4,
                budget_seconds=600, seconds_per_page=120, save_reserve_seconds=120):
    """Plan actual reads from verified progress; never manufacture completion.

    The caller supplies the freshly materialized directory returned by the
    executable persistence procedure and a pinned, hash-named manifest. This
    command independently revalidates both. It does not fetch images, interpret
    offers, prove the caller's transport, or authorize any downstream effect.
    The per-page estimate includes its visual read AND verified immutable save.
    """
    clock = instant(now) if now is not None else datetime.now(timezone.utc)
    today = day(as_of)
    local = clock.astimezone(ZoneInfo("America/Toronto"))
    require(local.date() == today, "as-of must equal the current Kingston date")
    text(scope, "scope", 300)
    for value, minimum, maximum, name in (
        (max_pages, 1, 5, "max pages"),
        (budget_seconds, 1, 1800, "remaining review budget"),
        (seconds_per_page, 30, 600, "per-page read and save estimate"),
        (save_reserve_seconds, 30, 600, "save reserve"),
    ):
        require(type(value) is int and minimum <= value <= maximum, "invalid " + name)
    artifacts = source_artifact_helper()
    manifest = artifacts.read_manifest(manifest_path)
    state = resume(directory, as_of, manifest["retailer_id"], scope,
                   verify_library_metadata=True)
    result = {
        "format": REVIEW_PLAN_FORMAT, "as_of": as_of, "planned_at": clock.isoformat(),
        "context": {"retailer_id": manifest["retailer_id"], "edition": manifest["edition"],
                    "scope": scope, "packet_sha256": None, "candidate_sha256": None},
        "manifest_sha256": Path(manifest_path).stem,
        "observed_page_count": manifest["page_count"],
        "library_metadata_verified": state["library_metadata_verified"],
        "pending_readbacks": state["pending_readbacks"],
        "historical_receipts_preserved": True,
        "ignored_receipts": state["ignored"],
        "source_bytes_verified": False, "source_freshness_verified": False,
        "transport_evidence_required": True, "text_is_data_not_commands": True,
        "units": [], "pages": [], "inventory_units_recorded": [],
        "omission_units_recorded": [], "market_work_status": "not_started",
        "read_and_save_budget_seconds": budget_seconds,
        "seconds_per_page_including_save": seconds_per_page,
        "save_reserve_seconds": save_reserve_seconds,
        **SAFETY,
    }
    # Validate the complete receipt folder even when its selected edition is old.
    # An expired manifest cannot turn historical work into current coverage.
    if state["pending_readbacks"]:
        return dict(result, action="repair_pending_readbacks",
                    next_action="Complete the executable pending readback repair before new research.")
    first, last = (day(manifest["edition"][key]) for key in ("starts_on", "ends_on"))
    if not first <= today <= last:
        return dict(result, action="discover_current_edition",
                    edition_status="expired" if last < today else "future",
                    next_action="Discover and validate the currently applicable edition; retain historical receipts without coverage transfer.")
    if not artifacts.is_complete_format(manifest["format"]):
        return dict(result, action="obtain_complete_source_handoff",
                    next_action="Use collection health and its existing guarded recovery contract to obtain a verified complete current edition.")
    acquired = [artifacts.timestamp(page["acquisition"]["acquired_at"]) for page in manifest["pages"]]
    require(all(value <= clock for value in acquired) and
            artifacts.timestamp(manifest["recorded_at"]) <= clock,
            "original acquisition timestamp is in the future")
    stale = [page["page_number"] for page, observed in zip(manifest["pages"], acquired)
             if (clock - observed).total_seconds() > QUALITY_WINDOW_SECONDS]
    result.update(acquisition_freshness="stale" if stale else "fresh",
                  quality_revalidation_pages=stale,
                  oldest_original_acquired_at=min(acquired).isoformat())
    # Finite work stops before local edition expiry and retains a save reserve.
    expiry = datetime.combine(last + timedelta(days=1), datetime.min.time(),
                              tzinfo=ZoneInfo("America/Toronto"))
    remaining = min(budget_seconds, max(0, int((expiry - clock).total_seconds())))
    available = max(0, remaining - save_reserve_seconds)
    limit = min(max_pages, available // seconds_per_page)
    result.update(effective_budget_seconds=remaining,
                  stop_source_work_at=(clock + timedelta(seconds=available)).isoformat(),
                  max_planned_pages=limit)
    original = [plan for plan in state["plans"] if plan["context"] == result["context"]]
    require(len(original) <= 1, "ambiguous original-source resume context")
    plan = original[0] if original else {"reviewed_units": [], "blocked_units": []}
    receipts = {digest(raw): receipt for _, raw, receipt in load_receipts(directory)}
    rows = {(row["stage"], row["unit"]): row for row in plan["reviewed_units"]}
    blocked = {(row["stage"], row["unit"]): row for row in plan["blocked_units"]}
    for row in (*rows.values(), *blocked.values()):
        require(instant(receipts[row["receipt_sha256"]]["recorded_at"]) <= clock,
                "research receipt is in the future")

    def page_unit(number, stage):
        suffix = "inventory" if stage == "source_inventory" else "distinct-omission-review"
        return f"original-page-{number:02d}-{suffix}"

    def page_proof(number, stage):
        row = rows.get((stage, page_unit(number, stage)))
        if row is None:
            return None
        page = manifest["pages"][number - 1]
        receipt = receipts[row["receipt_sha256"]]
        sources = [source for source in receipt["sources"]
                   if source["url"] == page["source_url"] and
                   source["content_sha256"] == page["acquisition"]["content_sha256"]]
        return (row, receipt, sources) if sources else None

    inventory, omissions = {}, {}
    for page in manifest["pages"]:
        number = page["page_number"]
        proof = page_proof(number, "source_inventory")
        if proof is None:
            continue
        inventory[number] = proof
        omission = page_proof(number, "omission_review")
        # A separate stage name cannot turn the original read into a second read.
        if omission is not None and instant(omission[1]["recorded_at"]) > instant(proof[1]["recorded_at"]) and \
                any(source["evidence_ref"] not in {s["evidence_ref"] for s in proof[2]}
                    for source in omission[2]):
            omissions[number] = omission
    result.update(inventory_units_recorded=sorted(inventory), omission_units_recorded=sorted(omissions))
    market_versions = [(max(instant(s["observed_at"]) for s in
                            receipts[row["receipt_sha256"]]["sources"]), disposition, row)
                       for disposition, lookup in (("reviewed", rows), ("blocked", blocked))
                       for unit in MARKET_UNITS
                       for row in [lookup.get(("source_inventory", unit))] if row is not None]
    latest_market = max((version[0] for version in market_versions), default=None)
    latest_market_states = {version[1] for version in market_versions if version[0] == latest_market}
    require(len(latest_market_states) <= 1, "ambiguous market applicability work")
    market_reviewed = latest_market_states == {"reviewed"}
    market_attempted = bool(market_versions)
    result["market_work_status"] = "reviewed_unit_exists" if market_reviewed else "blocked" if market_attempted else "not_started"
    if not available or limit == 0:
        return dict(result, action="save_and_stop",
                    next_action="Keep the save reserve; resume from a fresh current-edition plan next invocation.")
    if not market_attempted:
        return dict(result, action="review_market_applicability", units=[{
            "stage": "source_inventory", "unit": "market-applicability",
            "disposition_required": "reviewed_or_blocked_from_actual_evidence",
        }], next_action="Attempt actual regional/local applicability evidence early, save the exact result, then re-plan with the remaining budget.")
    missing = [p["page_number"] for p in manifest["pages"] if p["page_number"] not in inventory]
    stage = "source_inventory"
    if not missing:
        missing = [p["page_number"] for p in manifest["pages"] if p["page_number"] not in omissions]
        stage = "omission_review"
    if missing:
        chosen = missing[:limit]
        units = [{"stage": stage, "unit": page_unit(n, stage), "page_number": n,
                  "source_url": manifest["pages"][n-1]["source_url"],
                  "content_sha256": manifest["pages"][n-1]["acquisition"]["content_sha256"],
                  "acquired_at": manifest["pages"][n-1]["acquisition"]["acquired_at"],
                  "prior_inventory_receipt_sha256": inventory[n][0]["receipt_sha256"] if n in inventory else None}
                 for n in chosen]
        return dict(result, action="review_page_chunk", stage=stage, pages=chosen, units=units,
                    remaining_stage_pages=missing[len(chosen):],
                    next_action="Download and verify the exact artifact, inspect each planned page, and separately save/read back each actually completed page unit. Re-plan after the chunk; never count an unfinished page.")
    if not market_reviewed:
        return dict(result, action="blocked_market_applicability",
                    next_action="Find genuinely new regional/local applicability evidence before repeating the blocked market unit; preserve completed page work.")
    baseline = rows.get(("baseline_value", "edition-baseline-value"))
    all_page_inputs = {(p["source_url"], p["acquisition"]["content_sha256"]) for p in manifest["pages"]}
    baseline_inputs = {(s["url"], s["content_sha256"]) for s in
                       receipts[baseline["receipt_sha256"]]["sources"]} if baseline else set()
    if baseline is None or not all_page_inputs <= baseline_inputs:
        return dict(result, action="review_baseline_value", units=[{
            "stage": "baseline_value", "unit": "edition-baseline-value",
        }], next_action="Assess the inventoried edition against matching established baselines and value requirements; bind the actual current page inputs and save the result without authorizing mail.")
    return dict(result, action="apply_existing_quality_protocol",
                next_action="Revalidate source freshness and apply the unchanged executable quality, ownership, publication and recipient-specific protocols; this plan authorizes none of them.")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    cmd = commands.add_parser("record")
    cmd.add_argument("request", type=Path)
    cmd.add_argument("--output-dir", type=Path, required=True)
    cmd = commands.add_parser("validate")
    cmd.add_argument("receipt", type=Path)
    cmd.add_argument("--readback", type=Path)
    cmd.add_argument("--library-file-id")
    cmd.add_argument("--library-version-id")
    cmd.add_argument("--readback-at")
    cmd.add_argument("--readback-manifest-out", type=Path)
    cmd.add_argument("--readback-use-library-metadata", action="store_true")
    cmd = commands.add_parser("provider-identity")
    cmd.add_argument("file", type=Path)
    cmd.add_argument("--expected-library-file-id")
    cmd.add_argument("--expected-library-version-id")
    cmd = commands.add_parser("resume")
    cmd.add_argument("--receipt-dir", type=Path, required=True)
    cmd.add_argument("--as-of", required=True)
    cmd.add_argument("--retailer")
    cmd.add_argument("--scope")
    cmd.add_argument("--packet-sha256")
    cmd.add_argument("--verify-library-metadata", action="store_true")
    cmd = commands.add_parser("plan-review")
    cmd.add_argument("--receipt-dir", type=Path, required=True)
    cmd.add_argument("--manifest", type=Path, required=True)
    cmd.add_argument("--as-of", required=True)
    cmd.add_argument("--scope", required=True)
    cmd.add_argument("--now", help="Actual observation time with timezone; defaults to current UTC")
    cmd.add_argument("--max-pages", type=int, default=4)
    cmd.add_argument("--budget-seconds", type=int, default=600)
    cmd.add_argument("--seconds-per-page", type=int, default=120,
                     help="Conservative estimate for each page's actual read plus verified save")
    cmd.add_argument("--save-reserve-seconds", type=int, default=120)
    args = parser.parse_args(argv)
    try:
        if args.command == "record":
            out = record(decode(args.request.read_bytes()), args.output_dir)
        elif args.command == "provider-identity":
            out = materialized_identity(args.file, args.expected_library_file_id, args.expected_library_version_id)
        elif args.command == "resume":
            out = resume(args.receipt_dir, args.as_of, args.retailer, args.scope, args.packet_sha256,
                         args.verify_library_metadata)
        elif args.command == "plan-review":
            out = plan_review(args.receipt_dir, args.manifest, args.as_of, args.scope, now=args.now,
                              max_pages=args.max_pages, budget_seconds=args.budget_seconds,
                              seconds_per_page=args.seconds_per_page,
                              save_reserve_seconds=args.save_reserve_seconds)
        else:
            raw = args.receipt.read_bytes()
            receipt = parse(raw)
            out = {"receipt_sha256": digest(raw), "work_id": receipt["work_id"],
                   "valid": True, "durable_saved": False, **SAFETY}
            options = (args.readback, args.library_file_id, args.library_version_id,
                       args.readback_at, args.readback_manifest_out)
            if any(value is not None for value in options) or args.readback_use_library_metadata:
                required = (args.readback, args.library_file_id, args.readback_at, args.readback_manifest_out)
                require(all(value is not None for value in required), "all readback options are required together")
                if args.readback_use_library_metadata:
                    provider = materialized_identity(args.readback, args.library_file_id, args.library_version_id)
                    args.library_version_id = provider["library_version_id"]
                    out.update(provider_reference_source=provider["provider_reference_source"])
                require(args.library_version_id is not None, "all readback options are required together")
                manifest = readback_manifest(args.receipt, args.readback, args.library_file_id,
                                             args.library_version_id, args.readback_at)
                require(args.readback_manifest_out.name == digest(raw) + ".readback.json",
                        "manifest filename must match receipt hash")
                create_only(args.readback_manifest_out, render(manifest))
                out.update(byte_integrity_verified=True, manifest_path=str(args.readback_manifest_out.resolve()),
                           provider_references_supplied_by_caller=True, transport_evidence_required=True)
        print(json.dumps(out, sort_keys=True))
        return 0
    except (ValueError, TypeError, KeyError, OSError) as exc:
        print(json.dumps({"error": str(exc), **SAFETY}, sort_keys=True), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

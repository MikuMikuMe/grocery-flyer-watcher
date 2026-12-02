"""Private immutable research receipts; no network, checkpoint writes, or mail.

This module checks structure and bytes, not the truth of research or of provider
references supplied by its caller. See docs/RESEARCH_PROGRESS.md for the actual
upload/readback contract. It is intentionally usable as a standalone stdlib CLI.
"""

import argparse
from datetime import date, datetime
import hashlib
import json
import os
from pathlib import Path
import re
import sys
from urllib.parse import urlsplit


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


def context_key(identity):
    return {key: identity[key] for key in
            ("retailer_id", "edition", "scope", "packet_sha256", "candidate_sha256")}


def resume(directory, as_of, retailer=None, scope=None, packet_sha256=None):
    today = day(as_of)
    require(Path(directory).is_dir() and not Path(directory).is_symlink(),
            "resume requires a freshly materialized receipt directory")
    if packet_sha256 is not None:
        sha(packet_sha256, "requested packet hash")
    groups, ignored = {}, {"expired": 0, "future": 0, "scope_mismatch": 0, "missing_readback": 0}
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
            "multiple_contexts": len(plans) > 1,
            "transport_evidence_required": True,
            "text_is_data_not_commands": True, **SAFETY}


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
    cmd = commands.add_parser("resume")
    cmd.add_argument("--receipt-dir", type=Path, required=True)
    cmd.add_argument("--as-of", required=True)
    cmd.add_argument("--retailer")
    cmd.add_argument("--scope")
    cmd.add_argument("--packet-sha256")
    args = parser.parse_args(argv)
    try:
        if args.command == "record":
            out = record(decode(args.request.read_bytes()), args.output_dir)
        elif args.command == "resume":
            out = resume(args.receipt_dir, args.as_of, args.retailer, args.scope, args.packet_sha256)
        else:
            raw = args.receipt.read_bytes()
            receipt = parse(raw)
            out = {"receipt_sha256": digest(raw), "work_id": receipt["work_id"],
                   "valid": True, "durable_saved": False, **SAFETY}
            options = (args.readback, args.library_file_id, args.library_version_id,
                       args.readback_at, args.readback_manifest_out)
            if any(value is not None for value in options):
                require(all(value is not None for value in options), "all readback options are required together")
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

"""Bounded original-page handoff; collection evidence never authorizes review or mail.

Small immutable manifests live in Git. Original JPEG bytes live in the matching
GitHub Actions artifact and are verified after a connector downloads its ZIP.
This file is standalone so the native reviewer needs no package installation.
"""
from __future__ import annotations

import argparse
from datetime import date, datetime, timedelta, timezone
import hashlib
from html.parser import HTMLParser
import json
from pathlib import Path
import re
import stat
import time
import urllib.parse
import zipfile

FORMAT = "external-original-page-manifest-v3"
COMPLETE_V2_FORMAT = "external-original-page-manifest-v2"
LEGACY_FORMAT = "external-original-page-manifest-v1"
PILOT = "food-basics"
AUTHORITY = ("market_verified", "coverage_complete", "quality_authorized",
             "publication_authorized", "gmail_authorized")
MAX_PAGES = 64
MAX_PAGE_BYTES = 8 * 1024 * 1024
MAX_ADDITIONAL_PAGES = 4
MAX_MANIFEST_BYTES = 128 * 1024
MAX_EDITION_BYTES = 128 * 1024 * 1024
MAX_ACQUISITION_SECONDS = 300
MAX_BUNDLE_BYTES = MAX_EDITION_BYTES + MAX_MANIFEST_BYTES
MAX_LEGACY_BUNDLE_BYTES = MAX_PAGE_BYTES * (MAX_ADDITIONAL_PAGES + 1) + MAX_MANIFEST_BYTES
SHA = re.compile(r"[a-f0-9]{64}\Z")
ARCHIVE = re.compile(r"https://flyers\.smartcanucks\.ca/canada/(food-basics-flyer-[a-z0-9-]+)\Z")
MANIFEST_PATH = re.compile(r"data/external-page-manifests/food-basics/(\d{4}-\d{2}-\d{2})_(\d{4}-\d{2}-\d{2})/([a-f0-9]{64})\.json\Z")


class ArtifactError(ValueError):
    """Bounded public error codes; never embed response bodies or credentials."""


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def canonical(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2,
                       allow_nan=False) + "\n").encode()


def utcnow():
    return datetime.now(timezone.utc)


def iso(value):
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise ArtifactError("timezone_required")
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def timestamp(value):
    if not isinstance(value, str) or not value.endswith("Z"):
        raise ArtifactError("invalid_page_timestamp")
    try:
        result = datetime.fromisoformat(value[:-1] + "+00:00")
    except ValueError as exc:
        raise ArtifactError("invalid_page_timestamp") from exc
    if result.utcoffset() != timedelta(0):
        raise ArtifactError("invalid_page_timestamp")
    return result


def artifact_name(run_id, run_attempt):
    if not isinstance(run_id, str) or not re.fullmatch(r"[1-9][0-9]{0,24}", run_id) or \
            type(run_attempt) is not int or run_attempt < 1:
        raise ArtifactError("invalid_artifact_run")
    return f"food-basics-original-pages-{run_id}-{run_attempt}"


def member_name(number, sha):
    return f"pages/{number:04d}-{sha}.jpg"


def is_complete_format(value):
    return value in (FORMAT, COMPLETE_V2_FORMAT)


def ordered_inventory_urls(raw, archive_url):
    """Return actual original-image DOM order; asset suffixes are not page IDs."""
    archive = ARCHIVE.fullmatch(archive_url)
    if archive is None or not isinstance(raw, bytes) or not 0 < len(raw) <= 12_000_000:
        raise ArtifactError("invalid_page_inventory_source")
    original = re.compile(r"/uploads/pages/[0-9]+/[a-zA-Z0-9_-]+-[1-9][0-9]{0,3}\.jpg\Z")
    expected = re.compile(r"/uploads/pages/([0-9]+)/" + re.escape(archive[1]) + r"-[1-9][0-9]{0,3}\.jpg\Z")
    class Images(HTMLParser):
        def __init__(self):
            super().__init__(convert_charrefs=True)
            self.urls = []
            self.family = None
        def handle_starttag(self, tag, attrs):
            if tag != 'img':
                return
            matches = []
            for key, value in attrs:
                if key not in ('src', 'data-src', 'data-original') or not value:
                    continue
                url = urllib.parse.urljoin(archive_url, value)
                parsed = urllib.parse.urlsplit(url)
                if not original.fullmatch(parsed.path):
                    continue
                match = expected.fullmatch(parsed.path)
                if parsed.scheme != 'https' or parsed.netloc != 'flyers.smartcanucks.ca' or \
                        parsed.query or parsed.fragment or match is None or \
                        (self.family is not None and self.family != match[1]):
                    raise ArtifactError('mixed_original_page_family')
                self.family = match[1]
                if url not in matches:
                    matches.append(url)
            if len(matches) > 1:
                raise ArtifactError('conflicting_original_image_attributes')
            if matches:
                if matches[0] in self.urls:
                    raise ArtifactError('duplicate_original_page_url')
                self.urls.append(matches[0])
                if len(self.urls) > MAX_PAGES:
                    raise ArtifactError('excessive_original_pages')
    parser = Images()
    parser.feed(raw.decode('utf-8', errors='replace'))
    return dict(enumerate(parser.urls, 1))


def validate_value(value):
    keys = {"format", "retailer_id", "edition", "archive_url", "inventory_url",
            "inventory_sha256", "inventory_observed_at", "recorded_at", "page_count", "pages",
            "bundle", *AUTHORITY}
    if isinstance(value, dict) and value.get("format") == FORMAT:
        keys.add("page_numbering")
    if not isinstance(value, dict) or set(value) != keys or value.get("format") not in (FORMAT, COMPLETE_V2_FORMAT, LEGACY_FORMAT) or \
            value.get("retailer_id") != PILOT or any(value.get(k) is not False for k in AUTHORITY):
        raise ArtifactError("invalid_page_manifest")
    if value["format"] == FORMAT and value["page_numbering"] != "observed_inventory_order":
        raise ArtifactError("invalid_page_numbering")
    archive = ARCHIVE.fullmatch(value.get("archive_url", ""))
    if archive is None or value["inventory_url"] != value["archive_url"] + "/all" or \
            not isinstance(value["inventory_sha256"], str) or not SHA.fullmatch(value["inventory_sha256"]):
        raise ArtifactError("invalid_page_inventory_source")
    e = value["edition"]
    try:
        if set(e) != {"starts_on", "ends_on"}:
            raise ValueError
        first, last = (date.fromisoformat(e[k]) for k in ("starts_on", "ends_on"))
        if (first.isoformat(), last.isoformat()) != (e["starts_on"], e["ends_on"]) or not 0 <= (last-first).days <= 8:
            raise ValueError
    except (ValueError, TypeError, KeyError) as exc:
        raise ArtifactError("invalid_page_edition") from exc
    observed = timestamp(value["inventory_observed_at"])
    recorded = timestamp(value["recorded_at"])
    if observed > recorded:
        raise ArtifactError("inventory_after_manifest")
    pages = value["pages"]
    if not isinstance(pages, list) or not 1 <= len(pages) <= MAX_PAGES or \
            type(value["page_count"]) is not int or value["page_count"] != len(pages):
        raise ArtifactError("invalid_original_page_count")
    family = None
    urls = set()
    for number, page in enumerate(pages, 1):
        if not isinstance(page, dict) or set(page) != {"page_number", "source_url", "acquisition"} or \
                type(page["page_number"]) is not int or page["page_number"] != number:
            raise ArtifactError("non_contiguous_original_pages")
        suffix = r"[1-9][0-9]{0,3}" if value["format"] == FORMAT else str(number)
        url = re.fullmatch(r"https://flyers\.smartcanucks\.ca/uploads/pages/([0-9]+)/" +
                           re.escape(archive[1]) + "-" + suffix + r"\.jpg", page["source_url"])
        if url is None or (family is not None and family != url[1]) or page["source_url"] in urls:
            raise ArtifactError("mixed_original_page_family")
        family = url[1]
        urls.add(page["source_url"])
        a = page["acquisition"]
        if a is None:
            continue
        if not isinstance(a, dict) or set(a) != {"acquired_at", "content_sha256", "byte_count", "media_type", "artifact"} or \
                not isinstance(a["content_sha256"], str) or not SHA.fullmatch(a["content_sha256"]) or \
                type(a["byte_count"]) is not int or not 3 <= a["byte_count"] <= MAX_PAGE_BYTES or a["media_type"] != "image/jpeg":
            raise ArtifactError("invalid_page_acquisition")
        if timestamp(a["acquired_at"]) > recorded:
            raise ArtifactError("page_acquisition_after_manifest")
        artifact = a["artifact"]
        if not isinstance(artifact, dict) or set(artifact) != {"run_id", "run_attempt", "name", "member"} or \
                artifact["name"] != artifact_name(artifact["run_id"], artifact["run_attempt"]) or \
                artifact["member"] != member_name(number, a["content_sha256"]):
            raise ArtifactError("invalid_page_artifact_reference")
    complete = is_complete_format(value["format"])
    bundle = value["bundle"]
    max_members = MAX_PAGES if complete else MAX_ADDITIONAL_PAGES + 1
    if not isinstance(bundle, dict) or set(bundle) != {"run_id", "run_attempt", "name", "pages"} or \
            bundle["name"] != artifact_name(bundle["run_id"], bundle["run_attempt"]) or \
            not isinstance(bundle["pages"], list) or not 1 <= len(bundle["pages"]) <= max_members or \
            any(type(n) is not int or not 1 <= n <= len(pages) for n in bundle["pages"]) or \
            bundle["pages"] != sorted(set(bundle["pages"])):
        raise ArtifactError("invalid_page_bundle")
    for number in bundle["pages"]:
        a = pages[number-1]["acquisition"]
        if a is None or any(a["artifact"][key] != bundle[key] for key in ("run_id", "run_attempt", "name")):
            raise ArtifactError("page_bundle_mismatch")
    owned = [p["page_number"] for p in pages if p["acquisition"] is not None and
             p["acquisition"]["artifact"]["name"] == bundle["name"]]
    if owned != bundle["pages"]:
        raise ArtifactError("unlisted_page_bundle_member")
    if complete:
        if bundle["pages"] != list(range(1, len(pages) + 1)):
            raise ArtifactError("incomplete_edition_bundle")
        if sum(p["acquisition"]["byte_count"] for p in pages) > MAX_EDITION_BYTES:
            raise ArtifactError("edition_byte_budget_exceeded")
        oldest = min(timestamp(p["acquisition"]["acquired_at"]) for p in pages)
        if (recorded - oldest).total_seconds() > MAX_ACQUISITION_SECONDS:
            raise ArtifactError("edition_acquisition_window_exceeded")
    return value


def read_manifest(path):
    path = Path(path)
    if path.is_symlink():
        raise ArtifactError("page_manifest_symlink")
    raw = path.read_bytes()
    if len(raw) > MAX_MANIFEST_BYTES or not SHA.fullmatch(path.stem) or digest(raw) != path.stem:
        raise ArtifactError("page_manifest_digest_mismatch")
    try:
        value = validate_value(json.loads(raw))
    except (json.JSONDecodeError, TypeError) as exc:
        raise ArtifactError("invalid_page_manifest") from exc
    if canonical(value) != raw:
        raise ArtifactError("noncanonical_page_manifest")
    return value


def validate_manifest(root, path):
    """Verify Git metadata; this deliberately does not claim artifact availability."""
    root = Path(root).resolve()
    path = Path(path)
    path = path if path.is_absolute() else root / path
    try:
        relative = path.relative_to(root).as_posix()
    except ValueError as exc:
        raise ArtifactError("page_manifest_outside_root") from exc
    match = MANIFEST_PATH.fullmatch(relative)
    if match is None or path.resolve() != root / relative:
        raise ArtifactError("invalid_page_manifest_path")
    value = read_manifest(path)
    if value["edition"] != {"starts_on": match[1], "ends_on": match[2]}:
        raise ArtifactError("page_manifest_edition_mismatch")
    return value


def previous_pages(root, edition, archive_url, urls, now):
    root = Path(root).resolve()
    directory = root / "data/external-page-manifests/food-basics" / (edition["starts_on"] + "_" + edition["ends_on"])
    records = sorted(directory.glob("*.json"))
    if len(records) > 512:
        raise ArtifactError("excessive_page_manifest_history")
    previous = {}
    for path in records:
        manifest = validate_manifest(root, path)
        if manifest["archive_url"] != archive_url:
            continue
        if max(timestamp(manifest["inventory_observed_at"]), timestamp(manifest["recorded_at"])) > now + timedelta(minutes=5):
            raise ArtifactError("future_page_inventory")
        for page in manifest["pages"]:
            number = page["page_number"]
            if urls.get(number) != page["source_url"] or page["acquisition"] is None:
                continue
            old = previous.get(number)
            current_time = timestamp(page["acquisition"]["acquired_at"])
            if old is None or current_time > timestamp(old["acquisition"]["acquired_at"]):
                previous[number] = page
            elif current_time == timestamp(old["acquisition"]["acquired_at"]) and old != page:
                raise ArtifactError("conflicting_page_acquisitions")
    return previous


def choose_pages(urls, previous, now, limit=MAX_ADDITIONAL_PAGES, requested=None):
    """Missing pages first, then oldest actual acquisitions; page 1 is fetched upstream."""
    if type(limit) is not int or not 1 <= limit <= MAX_ADDITIONAL_PAGES:
        raise ArtifactError("invalid_page_batch_limit")
    requested = requested or []
    if not isinstance(requested, list) or len(requested) > limit or len(set(requested)) != len(requested) or \
            any(type(n) is not int or n not in urls for n in requested):
        raise ArtifactError("invalid_requested_pages")
    priority = [n for n in requested if n != 1]
    missing = [n for n in sorted(urls) if n != 1 and n not in previous]
    # Refresh even before six hours if the bounded queue has spare capacity.
    older = sorted((n for n in urls if n != 1 and n in previous),
                   key=lambda n: (timestamp(previous[n]["acquisition"]["acquired_at"]), n))
    return (priority + [n for n in missing + older if n not in priority])[:limit]


def write_new(path, raw):
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_symlink():
        raise ArtifactError("artifact_symlink")
    if path.exists():
        if path.read_bytes() != raw:
            raise ArtifactError("immutable_page_conflict")
    else:
        with path.open("xb") as handle:
            handle.write(raw)


def acquire(root, artifact_dir, *, archive_url, edition, inventory_url,
            inventory_raw, inventory_observed_at, urls, page_one_bytes, page_one_acquired_at, get,
            run_id, run_attempt, clock=utcnow, limit=None, requested=None,
            monotonic=time.monotonic, deadline=None):
    """Refresh the complete finite edition; explicit legacy limits retain the v1 API.

    No successful handoff is written until every selected image passes the bounds.
    Production also runs this process under collection_health's hard 360s timeout.
    """
    root = Path(root).resolve()
    started = monotonic()
    deadline = min(deadline, started + MAX_ACQUISITION_SECONDS) if deadline is not None else started + MAX_ACQUISITION_SECONDS
    def check_time():
        if monotonic() >= deadline:
            raise ArtifactError("edition_time_budget_exceeded")
    check_time()
    artifact_dir = Path(artifact_dir)
    if artifact_dir.exists() or artifact_dir.is_symlink():
        raise ArtifactError("artifact_output_exists")
    if sorted(urls) != list(range(1, len(urls)+1)) or not 1 <= len(urls) <= MAX_PAGES:
        raise ArtifactError("non_contiguous_original_pages")
    if limit is None and ordered_inventory_urls(inventory_raw, archive_url) != urls:
        raise ArtifactError("observed_inventory_order_mismatch")
    bundle_name = artifact_name(run_id, run_attempt)
    previous = previous_pages(root, edition, archive_url, urls, clock())
    complete = limit is None
    if complete:
        # Preserve the old dispatch input as a bounded ordering hint. Every page
        # is refreshed regardless of its old timestamp or unchanged image hash.
        priority = choose_pages(urls, previous, clock(), requested=requested)
        selected = [1] + priority + [n for n in sorted(urls) if n != 1 and n not in priority]
    else:
        selected = [1] + choose_pages(urls, previous, clock(), limit, requested)
    data = {}
    total_bytes = 0
    for number in selected:
        check_time()
        raw = page_one_bytes if number == 1 else get(urls[number])
        check_time()
        acquired = page_one_acquired_at if number == 1 else iso(clock())
        if not isinstance(raw, bytes) or not raw.startswith(b"\xff\xd8\xff") or not 3 <= len(raw) <= MAX_PAGE_BYTES:
            raise ArtifactError("invalid_original_page_bytes")
        total_bytes += len(raw)
        if total_bytes > MAX_EDITION_BYTES:
            raise ArtifactError("edition_byte_budget_exceeded")
        sha = digest(raw)
        data[number] = raw
        previous[number] = {"page_number": number, "source_url": urls[number],
                            "acquisition": {"acquired_at": acquired, "content_sha256": sha,
                            "byte_count": len(raw), "media_type": "image/jpeg", "artifact": {
                            "run_id": run_id, "run_attempt": run_attempt, "name": bundle_name,
                            "member": member_name(number, sha)}}}
    manifest = {"format": FORMAT if complete else LEGACY_FORMAT, "retailer_id": PILOT, "edition": edition,
                "archive_url": archive_url, "inventory_url": inventory_url,
                "inventory_sha256": digest(inventory_raw),
                "inventory_observed_at": inventory_observed_at, "recorded_at": iso(clock()), "page_count": len(urls),
                "pages": [previous.get(n, {"page_number": n, "source_url": urls[n], "acquisition": None}) for n in sorted(urls)],
                "bundle": {"run_id": run_id, "run_attempt": run_attempt,
                           "name": bundle_name, "pages": sorted(selected)},
                **{key: False for key in AUTHORITY}}
    if complete:
        manifest["page_numbering"] = "observed_inventory_order"
    validate_value(manifest)
    raw = canonical(manifest)
    if len(raw) > MAX_MANIFEST_BYTES:
        raise ArtifactError("page_manifest_too_large")
    directory = Path(root) / "data/external-page-manifests/food-basics" / (edition["starts_on"] + "_" + edition["ends_on"])
    path = directory / (digest(raw) + ".json")
    # Finish the local artifact first. Remote persistence is checked independently.
    for number, image in data.items():
        check_time()
        write_new(artifact_dir / member_name(number, digest(image)), image)
    check_time()
    write_new(artifact_dir / "manifest.json", raw)
    write_new(path, raw)
    return path, manifest


def verify_bundle(manifest, zip_path, output_dir, pages):
    """Validate the downloaded artifact and write requested original bytes unchanged."""
    validate_value(manifest)
    if not pages or any(type(n) is not int or not 1 <= n <= manifest["page_count"] for n in pages) or len(set(pages)) != len(pages):
        raise ArtifactError("invalid_requested_pages")
    zip_path = Path(zip_path)
    if zip_path.stat().st_size > MAX_BUNDLE_BYTES + 1024 * 1024:
        raise ArtifactError("page_zip_too_large")
    try:
        with zipfile.ZipFile(zip_path) as archive:
            entries = archive.infolist()
            names = [entry.filename for entry in entries]
            if len(names) != len(set(names)) or len(entries) > MAX_PAGES + 2 or \
                    sum(entry.file_size for entry in entries) > MAX_BUNDLE_BYTES or \
                    any(stat.S_ISLNK(entry.external_attr >> 16) or entry.flag_bits & 1 for entry in entries):
                raise ArtifactError("unsafe_page_zip")
            meta = archive.getinfo("manifest.json")
            if meta.file_size > MAX_MANIFEST_BYTES:
                raise ArtifactError("page_manifest_too_large")
            raw = archive.read(meta)
            bundled = validate_value(json.loads(raw))
            if canonical(bundled) != raw:
                raise ArtifactError("noncanonical_page_manifest")
            if bundled["format"] == LEGACY_FORMAT and (len(entries) > MAX_ADDITIONAL_PAGES + 3 or
                    sum(entry.file_size for entry in entries) > MAX_LEGACY_BUNDLE_BYTES):
                raise ArtifactError("unsafe_page_zip")
            if any(bundled[key] != manifest[key] for key in ("edition", "archive_url", "inventory_url")):
                raise ArtifactError("wrong_page_artifact_edition")
            expected = {"manifest.json"} | {bundled["pages"][n-1]["acquisition"]["artifact"]["member"] for n in bundled["bundle"]["pages"]}
            if set(names) - {"pages/"} != expected:
                raise ArtifactError("unexpected_page_zip_member")
            if "pages/" in names and (not archive.getinfo("pages/").is_dir() or archive.getinfo("pages/").file_size):
                raise ArtifactError("unexpected_page_zip_member")
            verified = {}
            # Verify every advertised byte in this bounded ZIP, not just selected pages.
            for n in bundled["bundle"]["pages"]:
                acquisition = bundled["pages"][n-1]["acquisition"]
                member = acquisition["artifact"]["member"]
                if archive.getinfo(member).file_size != acquisition["byte_count"]:
                    raise ArtifactError("page_byte_count_mismatch")
                image = archive.read(member)
                if not image.startswith(b"\xff\xd8\xff") or digest(image) != acquisition["content_sha256"]:
                    raise ArtifactError("original_page_digest_mismatch")
                if n in pages:
                    verified[n] = image
            for n in pages:
                if n not in verified or manifest["pages"][n-1] != bundled["pages"][n-1]:
                    raise ArtifactError("requested_page_artifact_mismatch")
    except (zipfile.BadZipFile, KeyError, json.JSONDecodeError, RuntimeError) as exc:
        raise ArtifactError("invalid_original_page_zip") from exc
    output = []
    for n in pages:
        page = manifest["pages"][n-1]
        acquisition = page["acquisition"]
        path = Path(output_dir) / Path(acquisition["artifact"]["member"]).name
        write_new(path, verified[n])
        output.append({"page_number": n, "path": str(path), "source_url": page["source_url"],
                       "content_sha256": acquisition["content_sha256"], "byte_count": acquisition["byte_count"],
                       "acquired_at": acquisition["acquired_at"], "byte_integrity_verified": True})
    return {"format": "verified-original-page-extraction-v1", "edition": manifest["edition"],
            "pages": output, "artifact_name": bundled["bundle"]["name"],
            "source_freshness": "measure_from_acquired_at", **{key: False for key in AUTHORITY}}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    inspect = commands.add_parser("inspect")
    inspect.add_argument("manifest", type=Path)
    extract = commands.add_parser("extract")
    extract.add_argument("manifest", type=Path)
    extract.add_argument("zip", type=Path)
    extract.add_argument("--output-dir", type=Path, required=True)
    extract.add_argument("--pages", type=int, nargs="+", required=True)
    args = parser.parse_args(argv)
    try:
        manifest = read_manifest(args.manifest)
        result = manifest if args.command == "inspect" else verify_bundle(manifest, args.zip, args.output_dir, args.pages)
        print(json.dumps(result, sort_keys=True, indent=2))
    except (ArtifactError, OSError, TypeError, ValueError) as exc:
        print(json.dumps({"status": "blocked", "code": str(exc) if isinstance(exc, ArtifactError) else type(exc).__name__}))
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

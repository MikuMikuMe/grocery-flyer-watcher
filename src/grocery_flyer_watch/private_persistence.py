"""Execute private Library save/readback transactions using the trusted Library skill.

Run with an explicitly resolved Library skill installation and a private working
directory. No credentials, transfer URLs, provider metadata, or research are
invented here. This command never dispatches collection, publishes, or sends mail.
"""

import argparse
from contextlib import contextmanager, redirect_stdout
from datetime import datetime, timezone
import hashlib
import importlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import sys
import tempfile
import time

try:
    from . import research_progress as research
except ImportError:
    # Pinned standalone entrypoints also work with Python's safe-path mode.
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import research_progress as research


CONNECTOR = "connector_openai_library"
RECOVERY_SUFFIX = ".collection-recovery.json"
MAX_LIST_PAGES = 100
RESEARCH_NAME = re.compile(r"[a-f0-9]{64}(?:\.readback)?\.json\Z")
RECOVERY_NAME = re.compile(r"[a-f0-9]{64}\.collection-recovery\.json\Z")
ERROR_CODE = re.compile(r"[a-z][a-z0-9_]{0,100}\Z")
VISIBILITY_DELAYS = (1, 2, 4, 8, 15)
TRANSIENT_READ_CODES = {"library_bridge_listing_unavailable", "library_independent_download_unavailable"}


class PersistenceError(ValueError):
    """Bounded error codes; provider responses and signed URLs are not printed."""


def require(condition, code):
    if not condition:
        raise PersistenceError(code)


def now():
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def payload(result):
    require(isinstance(result, dict) and not result.get("isError"), "library_call_failed")
    value = result
    for _ in range(4):
        if isinstance(value.get("structuredContent"), dict):
            value = value["structuredContent"]
        else:
            break
    if "items" in value:
        return value
    texts = value.get("content", [])
    if isinstance(texts, list):
        parsed = []
        for part in texts:
            if isinstance(part, dict) and part.get("type") == "text":
                try:
                    candidate = json.loads(part.get("text", ""))
                except (ValueError, TypeError):
                    continue
                if isinstance(candidate, dict) and "items" in candidate:
                    parsed.append(candidate)
        require(len(parsed) == 1, "invalid_library_listing")
        return parsed[0]
    raise PersistenceError("invalid_library_listing")


@contextmanager
def working_directory(path):
    previous = Path.cwd()
    os.chdir(path)
    try:
        yield
    finally:
        os.chdir(previous)


class LibrarySkillTransport:
    """Thin adapter around the installed skill's actual executable workflows.

    The hosted-apps bridge is a runtime capability, not a token supplied by the
    model. A runtime lacking it fails preflight before any private create.
    """

    def __init__(self, skill_root):
        root = Path(skill_root)
        require(root.is_absolute(), "library_skill_root_must_be_absolute")
        scripts = (root / "scripts").resolve()
        names = ("library_hosted_apps", "library_file_transfer", "library_download", "library_upload")
        require((root / "SKILL.md").is_file() and all((scripts / (n + ".py")).is_file() for n in names),
                "resolved_library_skill_incomplete")
        for name in names:
            cached = sys.modules.get(name)
            require(cached is None or Path(cached.__file__).resolve() == scripts / (name + ".py"),
                    "library_helper_module_origin_conflict")
        sys.path.insert(0, str(scripts))
        modules = {name: importlib.import_module(name) for name in names}
        require(all(Path(modules[n].__file__).resolve() == scripts / (n + ".py") for n in names),
                "library_helper_module_origin_conflict")
        self.client = modules["library_hosted_apps"].HostedAppsClient()
        materializer = modules["library_file_transfer"].LibraryFileMaterializer()
        self.downloader = modules["library_download"].LibraryDownloadWorkflow(self.client, materializer)
        self.uploader = modules["library_upload"].LibraryUploadWorkflow(
            self.client, materializer, modules["library_upload"].SignedUrlUploader())

    def list_page(self, folder_path, cursor=None, include_folders=False):
        args = {"surface": "library", "library_path": folder_path, "recursive": False,
                "include_folders": include_folders, "limit": 200}
        if cursor is not None:
            args["cursor"] = cursor
        try:
            return self.client.call_tool(CONNECTOR, "list", args, timeout_seconds=60)
        except Exception as exc:
            raise PersistenceError("library_bridge_listing_unavailable") from exc

    def download(self, listing, indices, destination):
        # Complete original list response is passed unchanged to the skill.
        selection = "".join(f"{index:03d}" for index in indices)
        try:
            return self.downloader.run(json.dumps(listing), selection, destination)
        except Exception as exc:
            raise PersistenceError("library_independent_download_unavailable") from exc

    def upload(self, local_path, folder_id):
        # The trusted uploader occasionally emits signed-operation receipts on
        # stdout. Keep them private; return its structured result to the driver.
        with redirect_stdout(io.StringIO()):
            return self.uploader.run({"uploads": [{"local_path": str(local_path),
                "purpose": "create_library_file", "directory_id": folder_id,
                "library_artifact_type": "other"}]})


class Persistence:
    def __init__(self, transport, work_dir, folder_path, folder_id, *, clock=now,
                 unresolved_names=(), sleep=time.sleep):
        self.transport = transport
        self.work_dir = research.private_destination(work_dir)
        self.work_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        require(not self.work_dir.is_symlink(), "private_work_dir_is_symlink")
        path = PurePosixPath(folder_path)
        require(isinstance(folder_path, str) and folder_path.startswith("/") and
                str(path) == folder_path and len(path.parts) > 1 and
                all(part not in (".", "..") for part in path.parts), "invalid_private_folder_path")
        require(isinstance(folder_id, str) and bool(folder_id.strip()), "missing_private_folder_id")
        self.folder_path, self.folder_id, self.clock = folder_path, folder_id, clock
        self.sleep = sleep
        self.unresolved_names = set(unresolved_names)
        require(all(RESEARCH_NAME.fullmatch(n) or RECOVERY_NAME.fullmatch(n)
                    for n in self.unresolved_names), "invalid_unresolved_name")
        self.bound = False
        self.known_pending = set(self.unresolved_names)

    def listing(self, path=None, *, include_folders=False):
        pages, entries, cursors, ids = [], [], set(), set()
        cursor = None
        for _ in range(MAX_LIST_PAGES):
            raw = self.transport.list_page(path or self.folder_path, cursor, include_folders)
            data = payload(raw)
            require(isinstance(data.get("items"), list) and not data.get("warnings") and
                    not data.get("partial"), "incomplete_library_listing")
            page = len(pages)
            pages.append(raw)
            for index, entry in enumerate(data["items"]):
                require(isinstance(entry, dict), "invalid_library_entry")
                file_id = entry.get("library_file_id") or entry.get("id")
                require(isinstance(file_id, str) and file_id and file_id not in ids,
                        "duplicate_or_missing_listing_identity")
                ids.add(file_id)
                entries.append({"entry": entry, "page": page, "index": index})
            cursor = data.get("next_cursor")
            if cursor is None:
                return {"pages": pages, "entries": entries, "observed_at": self.clock()}
            require(isinstance(cursor, str) and cursor and cursor not in cursors,
                    "invalid_library_listing_cursor")
            cursors.add(cursor)
        raise PersistenceError("library_listing_page_limit")

    def bind_folder(self):
        parent = str(PurePosixPath(self.folder_path).parent)
        result = self.listing(parent, include_folders=True)
        matches = [r["entry"] for r in result["entries"]
                   if r["entry"].get("kind") == "folder" and r["entry"].get("path") == self.folder_path]
        require(len(matches) == 1 and matches[0].get("id") == self.folder_id and
                matches[0].get("is_shared") is not True, "private_folder_binding_mismatch")
        self.bound = True

    def entries_named(self, snapshot, name):
        rows = [r for r in snapshot["entries"] if r["entry"].get("name") == name]
        require(len(rows) <= 1, "duplicate_immutable_provider_name")
        for row in rows:
            entry = row["entry"]
            require(entry.get("kind") == "file" and entry.get("path") == self.folder_path + "/" + name,
                    "provider_file_path_mismatch")
            require(isinstance(entry.get("library_file_id"), str) and
                    entry["library_file_id"].startswith(("libfile_", "libfile-")),
                    "provider_canonical_id_missing")
        return rows

    def download_rows(self, snapshot, rows):
        result = {}
        if not rows:
            return result
        destination = Path(tempfile.mkdtemp(prefix="readback-", dir=self.work_dir))
        by_page = {}
        for row in rows:
            by_page.setdefault(row["page"], []).append(row)
        for page, selected in by_page.items():
            with working_directory(self.work_dir):
                downloaded = self.transport.download(snapshot["pages"][page],
                    [r["index"] for r in selected], destination.name)
            require(isinstance(downloaded, dict) and not any(downloaded.get(key)
                    for key in ("partial", "warnings", "uninstalled")), "partial_library_readback")
            paths = downloaded.get("files")
            require(isinstance(paths, list) and len(paths) == len(selected), "incomplete_library_readback")
            expected = {r["entry"]["library_file_id"]: r["entry"] for r in selected}
            for value in paths:
                path = Path(value)
                require(path.is_file() and not path.is_symlink() and
                        path.resolve().is_relative_to(destination), "invalid_downloaded_path")
                identity = research.materialized_identity(path)
                entry = expected.pop(identity["library_file_id"], None)
                require(entry is not None and path.name == entry["name"], "downloaded_identity_mismatch")
                require(path.stat().st_size <= research.MAX_BYTES, "private_record_too_large")
                supplied = entry.get("version_id")
                if supplied is not None:
                    require(type(supplied) in (int, str) and str(supplied) == identity["library_version_id"],
                            "listed_provider_version_mismatch")
                require(entry["name"] not in result, "duplicate_downloaded_name")
                result[entry["name"]] = {"path": path, **identity}
            require(not expected, "incomplete_library_readback")
        return result

    def read_named(self, snapshot, name):
        rows = self.entries_named(snapshot, name)
        return self.download_rows(snapshot, rows).get(name)

    def read_visible(self, name, initial_snapshot=None):
        """Bounded fresh read probes for eventual visibility; this never creates a file."""
        for attempt in range(len(VISIBILITY_DELAYS) + 1):
            if attempt:
                self.sleep(VISIBILITY_DELAYS[attempt - 1])
            try:
                snapshot = initial_snapshot if attempt == 0 and initial_snapshot is not None else self.listing()
                item = self.read_named(snapshot, name)
            except PersistenceError as exc:
                if str(exc) not in TRANSIENT_READ_CODES or attempt == len(VISIBILITY_DELAYS):
                    raise
                continue
            if item is not None:
                return item
        return None

    def original(self, name, raw):
        require(isinstance(raw, bytes) and len(raw) <= research.MAX_BYTES and
                (RESEARCH_NAME.fullmatch(name) or RECOVERY_NAME.fullmatch(name)),
                "invalid_private_record")
        path = self.work_dir / "originals" / name
        research.create_only(path, raw)
        return path

    def marker(self, name, suffix):
        key = hashlib.sha256((self.folder_id + "\n" + name).encode()).hexdigest()
        return self.work_dir / "operations" / (key + suffix)

    def pending_creates(self):
        """Read immutable local markers and carry-in names without assuming absence is safe."""
        pending = {name: None for name in self.unresolved_names}
        for path in sorted((self.work_dir / "operations").glob("*.started.json")):
            require(path.is_file() and not path.is_symlink() and path.stat().st_size <= 32_000,
                    "invalid_private_operation_marker")
            marker = research.decode(path.read_bytes())
            require(isinstance(marker, dict), "invalid_private_operation_marker")
            if marker.get("folder_id") != self.folder_id:
                continue
            name = marker.get("name")
            require(isinstance(name, str) and (RESEARCH_NAME.fullmatch(name) or RECOVERY_NAME.fullmatch(name))
                    and isinstance(marker.get("sha256"), str)
                    and re.fullmatch(r"[a-f0-9]{64}", marker["sha256"])
                    and path == self.marker(name, ".started.json"), "invalid_private_operation_marker")
            completed = self.marker(name, ".completed.json")
            if completed.exists():
                require(completed.is_file() and not completed.is_symlink() and completed.stat().st_size <= 32_000,
                        "invalid_private_operation_marker")
                done = research.decode(completed.read_bytes())
                require(isinstance(done, dict) and done.get("name") == name and
                        done.get("sha256") == marker["sha256"] and done.get("folder_id") == self.folder_id,
                        "invalid_private_operation_marker")
            else:
                pending[name] = marker
        self.known_pending.update(pending)
        return pending

    def complete_marker(self, name, verified):
        research.create_only(self.marker(name, ".completed.json"), research.render({
            "name": name, "folder_id": self.folder_id, "sha256": verified["sha256"],
            "library_file_id": verified["library_file_id"],
            "library_version_id": verified["library_version_id"]}))
        self.unresolved_names.discard(name)
        self.known_pending.discard(name)

    def reconcile_uncertain(self):
        """Resolve every known uncertain create before any new name can be created."""
        require(self.bound, "folder_not_bound")
        pending = self.pending_creates()
        if not pending:
            return
        snapshot = self.listing()
        for name, marker in sorted(pending.items()):
            item = self.read_visible(name, snapshot)
            require(item is not None, "unresolved_previous_create")
            raw = item["path"].read_bytes()
            if marker is not None:
                require(research.digest(raw) == marker["sha256"], "uncertain_provider_bytes_differ")
            original = self.work_dir / "originals" / name
            if original.exists():
                require(original.is_file() and not original.is_symlink() and original.read_bytes() == raw,
                        "uncertain_provider_bytes_differ")
            if name.endswith(".readback.json"):
                receipt_name = name.removesuffix(".readback.json") + ".json"
                receipt_file = self.read_visible(receipt_name)
                require(receipt_file is not None, "uncertain_manifest_receipt_missing")
                receipt_raw = receipt_file["path"].read_bytes()
                require(research.digest(receipt_raw) + ".json" == receipt_name,
                        "uncertain_receipt_hash_mismatch")
                proof = research.validate_readback(research.decode(raw), receipt_raw, research.parse(receipt_raw))
                require(proof["library_file_id"] == receipt_file["library_file_id"] and
                        proof["library_version_id"] == receipt_file["library_version_id"],
                        "uncertain_manifest_provider_mismatch")
            elif name.endswith(RECOVERY_SUFFIX):
                try:
                    from . import collection_recovery as recovery
                except ImportError:
                    import collection_recovery as recovery
                record = recovery.validate_record(research.decode(raw))
                require(raw == recovery.health.canonical(record) and len(raw) <= 32_000 and
                        research.digest(raw) + RECOVERY_SUFFIX == name, "uncertain_recovery_bytes_invalid")
            else:
                research.parse(raw)
                require(research.digest(raw) + ".json" == name, "uncertain_receipt_hash_mismatch")
            self.complete_marker(name, self.verify_returned(item, raw))

    def verify_returned(self, item, raw, *, expected_id=None, expected_version=None):
        require(item is not None and item["path"].read_bytes() == raw, "immutable_provider_bytes_differ")
        if expected_id is not None:
            require(item["library_file_id"] == expected_id, "created_provider_id_mismatch")
        if expected_version is not None:
            require(item["library_version_id"] == expected_version, "created_provider_version_mismatch")
        return {"name": item["path"].name, "sha256": research.digest(raw),
                "library_file_id": item["library_file_id"], "library_version_id": item["library_version_id"],
                "readback_path": str(item["path"]), "readback_at": self.clock(),
                "independent_readback_verified": True}

    def persist_verified(self, name, raw):
        require(self.bound, "folder_not_bound")
        self.reconcile_uncertain()
        original = self.original(name, raw)
        snapshot = self.listing()
        existing = self.read_named(snapshot, name)
        if existing:
            verified = self.verify_returned(existing, raw)
            if self.marker(name, ".started.json").exists():
                self.complete_marker(name, verified)
            return dict(verified, created=False)
        started = self.marker(name, ".started.json")
        require(name not in self.unresolved_names and not started.exists(), "unresolved_previous_create")
        research.create_only(started, research.render({"name": name, "folder_id": self.folder_id,
            "sha256": research.digest(raw), "started_at": self.clock()}))
        self.known_pending.add(name)
        # Exactly one attempt in this invocation. An uncertain result never
        # triggers a second create; a fresh listing may recover accepted bytes.
        upload = None
        try:
            with working_directory(self.work_dir):
                upload = self.transport.upload(original, self.folder_id)
        except Exception:
            pass
        results = upload.get("results", []) if isinstance(upload, dict) else []
        returned = results[0] if len(results) == 1 and isinstance(results[0], dict) else {}
        accepted = returned.get("status") == "succeeded"
        expected_id, expected_version = None, None
        if accepted:
            expected_id = returned.get("library_file_id")
            require(isinstance(expected_id, str) and expected_id.startswith(("libfile_", "libfile-")),
                    "upload_success_missing_identity")
            version = returned.get("current_version_number")
            require(type(version) is int and version >= 0 and returned.get("local_metadata_applied") is True,
                    "upload_success_missing_metadata")
            expected_version = str(version)
        downloaded = self.read_visible(name)
        if downloaded is None:
            raise PersistenceError("create_not_visible_do_not_retry" if accepted else
                                   "uncertain_create_no_visible_match")
        verified = self.verify_returned(downloaded, raw, expected_id=expected_id, expected_version=expected_version)
        self.complete_marker(name, verified)
        return dict(verified, created=accepted, create_attempted=True, upload_reconciled=not accepted)

    def research_snapshot(self):
        snapshot = self.listing()
        names = [r["entry"].get("name") for r in snapshot["entries"]]
        require(all(isinstance(n, str) and RESEARCH_NAME.fullmatch(n) for n in names),
                "unexpected_research_folder_item")
        rows = [self.entries_named(snapshot, name)[0] for name in names]
        downloaded = self.download_rows(snapshot, rows)
        if downloaded:
            directories = {v["path"].parent for v in downloaded.values()}
            require(len(directories) == 1, "research_download_directory_mismatch")
            directory = directories.pop()
        else:
            directory = Path(tempfile.mkdtemp(prefix="empty-research-", dir=self.work_dir))
        return directory, downloaded

    def preflight(self):
        self.bind_folder()
        self.reconcile_uncertain()
        snapshot = self.listing()
        candidates = [r for r in snapshot["entries"] if r["entry"].get("kind") == "file"
                      and (RESEARCH_NAME.fullmatch(r["entry"].get("name", "")) or
                           RECOVERY_NAME.fullmatch(r["entry"].get("name", "")))]
        probe = self.download_rows(snapshot, candidates[:1])
        return {"status": "ready", "library_bridge_listing_verified": True,
                "independent_download_metadata_verified": bool(probe),
                "private_folder_binding_verified": True, "writes_tested": False,
                "file_count": len(snapshot["entries"]), **research.SAFETY}

    def complete_research(self, raw):
        receipt = research.parse(raw)
        name = research.digest(raw) + ".json"
        saved = self.persist_verified(name, raw)
        proof_name = name[:-5] + ".readback.json"
        # Preserve an existing manifest's original readback time. Regenerating it
        # with the current time after a lost upload response creates a conflict.
        existing = self.read_named(self.listing(), proof_name)
        if existing:
            proof_raw = existing["path"].read_bytes()
            proof = research.validate_readback(research.decode(proof_raw), raw, receipt)
            require(proof["library_file_id"] == saved["library_file_id"] and
                    proof["library_version_id"] == saved["library_version_id"],
                    "existing_readback_provider_mismatch")
            verified = dict(self.verify_returned(existing, proof_raw), created=False)
        else:
            proof_path = self.work_dir / "originals" / proof_name
            if proof_path.exists():
                proof_raw = proof_path.read_bytes()
                proof = research.validate_readback(research.decode(proof_raw), raw, receipt)
                require(proof["library_file_id"] == saved["library_file_id"] and
                        proof["library_version_id"] == saved["library_version_id"],
                        "pending_readback_provider_mismatch")
            else:
                proof = research.readback_manifest(self.work_dir / "originals" / name,
                    saved["readback_path"], saved["library_file_id"], saved["library_version_id"], saved["readback_at"])
                proof_raw = research.render(proof)
            verified = self.persist_verified(proof_name, proof_raw)
        return {"receipt": saved, "manifest": verified, "durable_saved": True, **research.SAFETY}

    def repair_research(self, as_of, retailer=None, scope=None):
        self.bind_folder()
        self.reconcile_uncertain()
        directory, _ = self.research_snapshot()
        before = research.resume(directory, as_of, retailer, scope, verify_library_metadata=True)
        repaired = []
        for pending in before["pending_readbacks"]:
            raw = (directory / (pending["receipt_sha256"] + ".json")).read_bytes()
            repaired.append(self.complete_research(raw))
        # A new complete provider download establishes what the next process
        # would actually see, not merely what this process has just generated.
        final_directory, _ = self.research_snapshot()
        after = research.resume(final_directory, as_of, retailer, scope, verify_library_metadata=True)
        require(not after["pending_readbacks"], "research_readback_backlog_remaining")
        return {"status": "verified", "repaired_count": len(repaired), "repaired": repaired,
                "fresh_directory": str(final_directory), "resume": after, **research.SAFETY}

    def save_research(self, request, as_of, retailer=None, scope=None):
        candidate = research.build(request)
        require((retailer is None or candidate["identity"]["retailer_id"] == retailer) and
                (scope is None or candidate["identity"]["scope"] == scope), "request_scope_mismatch")
        # Reconcile the matching backlog before creating another receipt.
        repaired = self.repair_research(as_of, retailer, scope)
        raw = research.render(candidate)
        for _, previous_raw, previous in research.load_receipts(repaired["fresh_directory"]):
            if previous["work_id"] == candidate["work_id"]:
                require(research.semantic_result(previous) == research.semantic_result(candidate),
                        "conflicting_immutable_research_work")
                raw = previous_raw
                break
        saved = self.complete_research(raw)
        directory, _ = self.research_snapshot()
        resume = research.resume(directory, as_of, retailer, scope, verify_library_metadata=True)
        require(not resume["pending_readbacks"], "research_readback_backlog_remaining")
        return {"status": "verified", "saved": saved, "repaired_count": repaired["repaired_count"],
                "fresh_directory": str(directory), "resume": resume, **research.SAFETY}

    def save_recovery(self, raw):
        try:
            from . import collection_recovery as recovery
        except ImportError:
            import collection_recovery as recovery
        record = recovery.validate_record(research.decode(raw))
        require(raw == recovery.health.canonical(record), "noncanonical_recovery_record")
        require(len(raw) <= 32_000, "recovery_record_too_large")
        require(PurePosixPath(self.folder_path).name != "research-receipts",
                "recovery_records_require_separate_parent_folder")
        self.bind_folder()
        saved = self.persist_verified(research.digest(raw) + RECOVERY_SUFFIX, raw)
        return {"status": "verified", "saved": saved, "dispatch_authorized": False, **research.SAFETY}

    def recovery_history(self):
        try:
            from . import collection_recovery as recovery
        except ImportError:
            import collection_recovery as recovery
        require(PurePosixPath(self.folder_path).name != "research-receipts",
                "recovery_records_require_separate_parent_folder")
        self.bind_folder()
        self.reconcile_uncertain()
        snapshot = self.listing()
        names = [r["entry"].get("name") for r in snapshot["entries"]
                 if r["entry"].get("kind") == "file" and
                 isinstance(r["entry"].get("name"), str) and r["entry"]["name"].endswith(RECOVERY_SUFFIX)]
        require(all(RECOVERY_NAME.fullmatch(n) for n in names), "invalid_recovery_folder_item")
        rows = [self.entries_named(snapshot, name)[0] for name in names]
        downloaded = self.download_rows(snapshot, rows)
        directories = {entry["path"].parent for entry in downloaded.values()}
        require(len(directories) <= 1, "recovery_download_directory_mismatch")
        directory = directories.pop() if directories else Path(tempfile.mkdtemp(prefix="empty-recovery-", dir=self.work_dir))
        evidence_dir = Path(tempfile.mkdtemp(prefix="listing-evidence-", dir=self.work_dir))
        evidence = evidence_dir / "provider-listing.json"
        research.create_only(evidence, research.render({"observed_at": snapshot["observed_at"],
            "folder_path": self.folder_path, "provider_responses": snapshot["pages"]}))
        history = {"format": "private-collection-recovery-history-v1",
            "observed_at": snapshot["observed_at"], "directory_id": self.folder_id,
            "listing_complete": True, "evidence_ref": str(evidence),
            "files": [{"name": name, "library_file_id": entry["library_file_id"],
                       "library_version_id": entry["library_version_id"]}
                      for name, entry in sorted(downloaded.items())]}
        recovery.read_attempts(directory, history, research.instant(self.clock()))
        return {"status": "verified", "attempts_directory": str(directory), "attempt_history": history,
                "record_count": len(downloaded), **research.SAFETY}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--library-skill-root", required=True)
    parser.add_argument("--work-dir", required=True)
    parser.add_argument("--folder-path", required=True)
    parser.add_argument("--folder-id", required=True)
    parser.add_argument("--unresolved-name", action="append", default=[],
                        help="Previously uncertain create: reconcile only, never repeat if absent")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("preflight")
    commands.add_parser("recovery-history")
    repair = commands.add_parser("repair-research")
    save = commands.add_parser("save-research")
    save.add_argument("request")
    for command in (repair, save):
        command.add_argument("--as-of", required=True)
        command.add_argument("--retailer")
        command.add_argument("--scope")
    recovery = commands.add_parser("save-recovery")
    recovery.add_argument("record")
    args = parser.parse_args(argv)
    persistence = None
    try:
        persistence = Persistence(None, args.work_dir,
            args.folder_path, args.folder_id, unresolved_names=args.unresolved_name)
        persistence.transport = LibrarySkillTransport(args.library_skill_root)
        if args.command == "preflight":
            result = persistence.preflight()
        elif args.command == "recovery-history":
            result = persistence.recovery_history()
        elif args.command == "repair-research":
            result = persistence.repair_research(args.as_of, args.retailer, args.scope)
        elif args.command == "save-research":
            result = persistence.save_research(research.decode(Path(args.request).read_bytes()),
                                               args.as_of, args.retailer, args.scope)
        else:
            result = persistence.save_recovery(Path(args.record).read_bytes())
        result["unresolved_names"] = sorted(persistence.pending_creates())
        result.update(folder_path=persistence.folder_path, folder_id=persistence.folder_id)
        print(json.dumps(result, sort_keys=True))
        return 0
    except Exception as exc:
        # Do not leak bridge responses, source text, credentials or signed URLs.
        code = str(exc) if isinstance(exc, PersistenceError) and ERROR_CODE.fullmatch(str(exc)) else (
            "private_record_validation_failed" if isinstance(exc, ValueError) else "private_persistence_failed")
        unresolved = set(n for n in args.unresolved_name if RESEARCH_NAME.fullmatch(n) or RECOVERY_NAME.fullmatch(n))
        complete = True
        if persistence is not None:
            unresolved = set(persistence.known_pending)
            try:
                unresolved.update(persistence.pending_creates())
            except Exception:
                complete = False
        print(json.dumps({"status": "blocked", "error": code, "durable_saved": False,
                          "folder_path": args.folder_path, "folder_id": args.folder_id,
                          "unresolved_names": sorted(unresolved), "unresolved_state_complete": complete,
                          "required_action": "reconcile_complete_listing_and_independent_readback_before_any_create",
                          "retry_without_reconciliation": False, **research.SAFETY}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

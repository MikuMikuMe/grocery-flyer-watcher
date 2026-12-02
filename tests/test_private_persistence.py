"""Synthetic adapter fixtures. These tests are not actual provider readbacks."""

from datetime import datetime, timezone
import copy
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from grocery_flyer_watch import collection_recovery as recovery
from grocery_flyer_watch import private_persistence as pp
from grocery_flyer_watch import research_progress as research


FOLDER = "/Private/research-receipts"
FOLDER_ID = "synthetic-private-folder"
TIME = "2026-12-02T18:00:00Z"


def request(unit="page 1"):
    return {"identity": {"retailer_id": "example", "edition": {"starts_on": "2026-12-01", "ends_on": "2026-12-07"},
            "scope": "Synthetic Ontario flyer", "stage": "source_inventory", "unit": unit,
            "packet_sha256": None, "candidate_sha256": None},
            "sources": [{"url": "https://example.invalid/page", "content_sha256": "a" * 64,
                         "observed_at": "2026-12-02T12:00:00Z", "evidence_ref": "synthetic original read"}],
            "disposition": "reviewed", "findings": ["Synthetic bounded inventory."],
            "next_work": {"stage": "source_inventory", "unit": "next page", "reason": "Unreviewed original."},
            "recorded_at": "2026-12-02T12:01:00Z"}


class FakeLibrary:
    def __init__(self, folder=FOLDER, page_size=200):
        self.folder, self.page_size = folder, page_size
        self.objects = []
        self.uploads, self.downloads, self.listings = [], [], []
        self.upload_mode = None
        self.hidden = set()
        self.visibility_delays = {}
        self.transient_download_failures = 0
        self.fail_manifest_read_once = False
        self.wrong_download_id = False
        self.omit_version = False
        self.partial = False
        self.parent_id = FOLDER_ID
        self.list_warning = False
        self.repeat_cursor = False

    def add(self, name, raw, version="0"):
        row = {"name": name, "raw": raw, "version": version,
               "id": "libfile_synthetic_" + str(len(self.objects))}
        self.objects.append(row)
        return row

    def listing_entry(self, row):
        return {"kind": "file", "name": row["name"], "path": self.folder + "/" + row["name"],
                "id": row["id"], "file_id": row["id"], "library_file_id": row["id"], "version_id": None}

    def list_page(self, path, cursor=None, include_folders=False):
        self.listings.append((path, cursor, include_folders))
        if path != self.folder:
            return {"structuredContent": {"items": [{"kind": "folder", "name": Path(self.folder).name,
                "path": self.folder, "id": self.parent_id}], "next_cursor": None, "warnings": []}}
        delayed = {name for name, remaining in self.visibility_delays.items() if remaining > 0}
        self.visibility_delays = {name: max(0, remaining - 1) for name, remaining in self.visibility_delays.items()}
        rows = [r for r in self.objects if r["name"] not in self.hidden and r["name"] not in delayed]
        start = int(cursor or 0)
        items = [self.listing_entry(r) for r in rows[start:start + self.page_size]]
        following = str(start + self.page_size) if start + self.page_size < len(rows) else None
        if self.repeat_cursor:
            following = "same"
        return {"structuredContent": {"items": items, "next_cursor": following,
            "warnings": ["synthetic partial listing"] if self.list_warning else []},
            "opaque_original_response": "preserve this complete response"}

    def download(self, listing, indices, destination):
        self.downloads.append((copy.deepcopy(listing), indices, destination))
        self.assert_listing_preserved(listing)
        if self.transient_download_failures:
            self.transient_download_failures -= 1
            raise pp.PersistenceError("library_independent_download_unavailable")
        paths = []
        for i in indices:
            entry = listing["structuredContent"]["items"][i]
            row = next(r for r in self.objects if r["id"] == entry["library_file_id"])
            if self.fail_manifest_read_once and row["name"].endswith(".readback.json"):
                self.fail_manifest_read_once = False
                raise OSError("synthetic interruption after accepted manifest upload")
            path = Path(destination).resolve() / self.folder.removeprefix("/") / row["name"]
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(row["raw"])
            os.setxattr(path, "user.library-file-id", ("libfile_wrong" if self.wrong_download_id else row["id"]).encode())
            if not self.omit_version:
                os.setxattr(path, "user.library-file-version", row["version"].encode())
            paths.append(str(path))
        result = {"files": paths}
        if self.partial:
            result.update(partial=True, warnings=["synthetic warning"])
        return result

    @staticmethod
    def assert_listing_preserved(listing):
        assert listing["opaque_original_response"] == "preserve this complete response"

    def upload(self, local_path, folder_id):
        assert folder_id == FOLDER_ID
        self.uploads.append(local_path.name)
        if self.upload_mode == "fail_before_acceptance":
            raise TimeoutError("synthetic uncertain write")
        row = self.add(local_path.name, local_path.read_bytes())
        if self.upload_mode == "lost_response":
            raise TimeoutError("synthetic response lost after acceptance")
        if self.upload_mode == "not_visible":
            self.hidden.add(row["name"])
        if self.upload_mode == "delayed_visibility":
            self.visibility_delays[row["name"]] = 2
        return {"results": [{"status": "succeeded", "library_file_id":
            "libfile_wrong" if self.upload_mode == "wrong_identity" else row["id"],
            "current_version_number": 0, "local_metadata_applied": self.upload_mode != "missing_metadata"}]}


@unittest.skipUnless(hasattr(os, "setxattr"), "Synthetic Library adapter requires xattrs")
class PrivatePersistenceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.transport = FakeLibrary()
        self.waits = []
        self.driver = self.make_driver()

    def make_driver(self, name="operation", folder=FOLDER, unresolved=()):
        return pp.Persistence(self.transport, self.root / name, folder, FOLDER_ID,
                              clock=lambda: TIME, unresolved_names=unresolved, sleep=self.waits.append)

    def add_receipt(self, unit="page 1"):
        raw = research.render(research.build(request(unit)))
        name = research.digest(raw) + ".json"
        self.transport.add(name, raw)
        return name, raw

    def test_save_research_is_complete_and_fresh_resume_works_at_version_zero(self):
        result = self.driver.save_research(request(), "2026-12-02")
        self.assertEqual(len(self.transport.uploads), 2)
        self.assertTrue(result["saved"]["durable_saved"])
        self.assertEqual(result["saved"]["receipt"]["library_version_id"], "0")
        self.assertEqual(len(result["resume"]["plans"][0]["reviewed_units"]), 1)
        self.assertEqual(result["resume"]["pending_readbacks"], [])
        self.assertTrue(all(result[k] is False for k in research.SAFETY))
        self.assertTrue(all(proof[k] is False for proof in result["resume"]["plans"] for k in research.SAFETY))

    def test_repair_drains_existing_backlog_without_reuploading_receipts(self):
        self.add_receipt("page 1")
        self.add_receipt("page 2")
        result = self.driver.repair_research("2026-12-02")
        self.assertEqual(result["repaired_count"], 2)
        self.assertTrue(all(n.endswith(".readback.json") for n in self.transport.uploads))
        self.assertEqual(len(self.transport.objects), 4)
        self.assertEqual(result["resume"]["ignored"]["missing_readback"], 0)

    def test_repeated_repair_and_semantically_identical_save_do_not_create_duplicates(self):
        self.driver.save_research(request(), "2026-12-02")
        altered = request()
        altered["recorded_at"] = "2026-12-02T13:01:00Z"
        again = self.make_driver("fresh-session").save_research(altered, "2026-12-02")
        self.assertEqual(len(self.transport.uploads), 2)
        self.assertFalse(again["saved"]["receipt"]["created"])
        self.assertFalse(again["saved"]["manifest"]["created"])

    def test_fresh_repair_after_accepted_manifest_and_failed_readback_reuses_original_timestamp(self):
        self.add_receipt()
        self.transport.fail_manifest_read_once = True
        with self.assertRaises(OSError):
            self.driver.repair_research("2026-12-02")
        manifest = next(r for r in self.transport.objects if r["name"].endswith(".readback.json"))
        old_bytes = manifest["raw"]
        next_driver = self.make_driver("new-session")
        next_driver.clock = lambda: "2026-12-02T19:00:00Z"
        result = next_driver.repair_research("2026-12-02")
        self.assertEqual(result["repaired_count"], 0)
        self.assertEqual(len(self.transport.uploads), 1)
        self.assertEqual(manifest["raw"], old_bytes)

    def test_lost_upload_response_reconciles_visible_exact_bytes_without_retry(self):
        self.transport.upload_mode = "lost_response"
        self.driver.bind_folder()
        name, raw = research.digest(b"{}") + ".json", b"{}"
        result = self.driver.persist_verified(name, raw)
        self.assertTrue(result["independent_readback_verified"])
        self.assertTrue(result["upload_reconciled"])
        self.assertFalse(result["created"])
        self.assertEqual(len(self.transport.uploads), 1)

    def test_uncertain_absent_create_blocks_retry_even_when_listing_empty(self):
        self.transport.upload_mode = "fail_before_acceptance"
        self.driver.bind_folder()
        name, raw = research.digest(b"{}") + ".json", b"{}"
        with self.assertRaisesRegex(pp.PersistenceError, "uncertain_create_no_visible_match"):
            self.driver.persist_verified(name, raw)
        with self.assertRaisesRegex(pp.PersistenceError, "unresolved_previous_create"):
            self.driver.persist_verified(name, raw)
        other = self.make_driver("another-session", unresolved=[name])
        other.bind_folder()
        with self.assertRaisesRegex(pp.PersistenceError, "unresolved_previous_create"):
            other.persist_verified(name, raw)
        self.assertEqual(len(self.transport.uploads), 1)

    def test_success_not_yet_visible_stops_then_reconciles_when_listing_catches_up(self):
        self.transport.upload_mode = "not_visible"
        self.driver.bind_folder()
        raw = research.render(research.build(request()))
        name = research.digest(raw) + ".json"
        with self.assertRaisesRegex(pp.PersistenceError, "create_not_visible_do_not_retry"):
            self.driver.persist_verified(name, raw)
        self.assertEqual(self.waits, list(pp.VISIBILITY_DELAYS))
        self.transport.hidden.clear()
        result = self.driver.persist_verified(name, raw)
        self.assertFalse(result["created"])
        self.assertEqual(len(self.transport.uploads), 1)
        self.assertEqual(self.driver.pending_creates(), {})

    def test_delayed_visibility_retries_fresh_reads_without_repeating_create(self):
        self.transport.upload_mode = "delayed_visibility"
        self.driver.bind_folder()
        raw = research.render(research.build(request()))
        name = research.digest(raw) + ".json"
        result = self.driver.persist_verified(name, raw)
        self.assertTrue(result["created"])
        self.assertTrue(result["independent_readback_verified"])
        self.assertEqual(self.transport.uploads, [name])
        self.assertEqual(self.waits, [1, 2])
        self.assertEqual(self.driver.pending_creates(), {})

    def test_transient_readback_error_retries_only_reads_and_retains_identity_checks(self):
        self.driver.bind_folder()
        self.transport.transient_download_failures = 1
        raw = research.render(research.build(request()))
        name = research.digest(raw) + ".json"
        result = self.driver.persist_verified(name, raw)
        self.assertTrue(result["independent_readback_verified"])
        self.assertEqual(self.transport.uploads, [name])
        self.assertEqual(self.waits, [1])
        self.transport.upload_mode = "wrong_identity"
        self.transport.transient_download_failures = 1
        changed = research.render(research.build(request("page 2")))
        with self.assertRaisesRegex(pp.PersistenceError, "created_provider_id_mismatch"):
            self.driver.persist_verified(research.digest(changed) + ".json", changed)
        self.assertEqual(len(self.transport.uploads), 2)
        self.assertEqual(len(self.driver.pending_creates()), 1)

    def test_new_filename_cannot_bypass_carried_or_local_uncertain_create(self):
        self.transport.upload_mode = "fail_before_acceptance"
        self.driver.bind_folder()
        raw = research.render(research.build(request()))
        name = research.digest(raw) + ".json"
        with self.assertRaisesRegex(pp.PersistenceError, "uncertain_create_no_visible_match"):
            self.driver.persist_verified(name, raw)
        self.assertEqual(list(self.driver.pending_creates()), [name])
        self.transport.upload_mode = None
        changed = request("new candidate filename")
        changed["recorded_at"] = "2026-12-02T13:01:00Z"
        for driver in (self.driver, self.make_driver("lost-scratch", unresolved=[name])):
            with self.subTest(work_dir=driver.work_dir):
                with self.assertRaisesRegex(pp.PersistenceError, "unresolved_previous_create"):
                    driver.save_research(changed, "2026-12-02")
        self.assertEqual(self.transport.uploads, [name])

    def test_carried_uncertain_receipt_is_reconciled_before_new_work(self):
        name, _ = self.add_receipt()
        driver = self.make_driver("fresh-carry", unresolved=[name])
        result = driver.save_research(request("page 2"), "2026-12-02")
        self.assertEqual(driver.pending_creates(), {})
        self.assertEqual(len(self.transport.uploads), 3)
        self.assertNotIn(name, self.transport.uploads)
        self.assertTrue(result["saved"]["durable_saved"])

    def test_carried_uncertain_manifest_keeps_original_timestamp(self):
        self.driver.save_research(request(), "2026-12-02")
        manifest = next(r for r in self.transport.objects if r["name"].endswith(".readback.json"))
        original = manifest["raw"]
        driver = self.make_driver("carry-manifest", unresolved=[manifest["name"]])
        driver.clock = lambda: "2026-12-02T19:00:00Z"
        driver.repair_research("2026-12-02")
        self.assertEqual(driver.pending_creates(), {})
        self.assertEqual(manifest["raw"], original)
        self.assertEqual(len(self.transport.uploads), 2)

    def test_cli_failure_redacts_provider_error_and_reports_uncertain_names(self):
        self.add_receipt()
        self.transport.fail_manifest_read_once = True
        argv = ["--library-skill-root", "/synthetic/library", "--work-dir", str(self.root / "cli"),
                "--folder-path", FOLDER, "--folder-id", FOLDER_ID,
                "repair-research", "--as-of", "2026-12-02"]
        stream = io.StringIO()
        with patch.object(pp, "LibrarySkillTransport", return_value=self.transport), redirect_stdout(stream):
            self.assertEqual(pp.main(argv), 1)
        failure = json.loads(stream.getvalue())
        manifest = next(r["name"] for r in self.transport.objects if r["name"].endswith(".readback.json"))
        self.assertEqual(failure["unresolved_names"], [manifest])
        self.assertEqual(failure["folder_path"], FOLDER)
        self.assertEqual(failure["folder_id"], FOLDER_ID)
        self.assertTrue(failure["unresolved_state_complete"])
        self.assertIn("before_any_create", failure["required_action"])
        stream = io.StringIO()
        with patch.object(pp, "LibrarySkillTransport", return_value=self.transport), \
                patch.object(self.transport, "download", side_effect=ValueError("https://private.invalid/?secret=redact")), \
                redirect_stdout(stream):
            self.assertEqual(pp.main(argv), 1)
        self.assertNotIn("private.invalid", stream.getvalue())
        self.assertNotIn("redact", stream.getvalue())
        self.assertEqual(json.loads(stream.getvalue())["unresolved_names"], [manifest])
        stream = io.StringIO()
        with patch.object(pp, "LibrarySkillTransport", return_value=self.transport), redirect_stdout(stream):
            self.assertEqual(pp.main(argv), 0)
        self.assertEqual(json.loads(stream.getvalue())["unresolved_names"], [])
        self.assertEqual(json.loads(stream.getvalue())["folder_path"], FOLDER)
        self.assertEqual(json.loads(stream.getvalue())["folder_id"], FOLDER_ID)

    def test_downloaded_wrong_identity_is_rejected(self):
        self.add_receipt()
        self.transport.wrong_download_id = True
        with self.assertRaisesRegex(pp.PersistenceError, "downloaded_identity_mismatch"):
            self.driver.repair_research("2026-12-02")
        self.assertEqual(self.transport.uploads, [])

    def test_missing_version_is_not_coerced_to_zero(self):
        self.add_receipt()
        self.transport.omit_version = True
        with self.assertRaisesRegex(ValueError, "metadata missing"):
            self.driver.preflight()
        self.assertEqual(self.transport.uploads, [])

    def test_noncanonical_version_is_rejected(self):
        self.add_receipt()
        self.transport.objects[0]["version"] = "00"
        with self.assertRaisesRegex(ValueError, "canonical nonnegative"):
            self.driver.preflight()

    def test_upload_identity_and_metadata_are_checked(self):
        for mode, expected in (("wrong_identity", "created_provider_id_mismatch"),
                               ("missing_metadata", "upload_success_missing_metadata")):
            with self.subTest(mode=mode):
                self.transport.upload_mode = mode
                driver = self.make_driver(mode)
                driver.bind_folder()
                raw = mode.encode()
                with self.assertRaisesRegex(pp.PersistenceError, expected):
                    driver.persist_verified(research.digest(raw) + ".json", raw)

    def test_immutable_conflicting_bytes_are_never_overwritten(self):
        name, raw = self.add_receipt()
        self.driver.bind_folder()
        with self.assertRaisesRegex(pp.PersistenceError, "immutable_provider_bytes_differ"):
            self.driver.persist_verified(name, raw + b" ")
        self.assertEqual(self.transport.uploads, [])

    def test_existing_manifest_for_changed_provider_version_remains_blocked(self):
        self.driver.save_research(request(), "2026-12-02")
        self.transport.objects[0]["version"] = "1"
        with self.assertRaisesRegex(ValueError, "version ID mismatch"):
            self.make_driver("changed-provider").repair_research("2026-12-02")
        self.assertEqual(len(self.transport.uploads), 2)

    def test_complete_pagination_downloads_original_responses_unchanged(self):
        self.transport.page_size = 1
        self.add_receipt("page 1")
        self.add_receipt("page 2")
        result = self.driver.repair_research("2026-12-02")
        self.assertEqual(result["repaired_count"], 2)
        self.assertTrue(any(cursor is not None for _, cursor, _ in self.transport.listings))
        self.assertTrue(all(r[0]["opaque_original_response"] for r in self.transport.downloads))

    def test_partial_list_or_download_stops_before_writes(self):
        self.add_receipt()
        self.transport.list_warning = True
        with self.assertRaisesRegex(pp.PersistenceError, "incomplete_library_listing"):
            self.driver.repair_research("2026-12-02")
        self.transport.list_warning = False
        self.transport.partial = True
        with self.assertRaisesRegex(pp.PersistenceError, "partial_library_readback"):
            self.driver.repair_research("2026-12-02")
        self.assertEqual(self.transport.uploads, [])

    def test_duplicate_provider_names_and_wrong_folder_binding_are_rejected(self):
        name, raw = self.add_receipt()
        self.transport.add(name, raw)
        with self.assertRaisesRegex(pp.PersistenceError, "duplicate_immutable_provider_name"):
            self.driver.repair_research("2026-12-02")
        self.transport.parent_id = "another-folder"
        with self.assertRaisesRegex(pp.PersistenceError, "folder_binding_mismatch"):
            self.driver.preflight()
        self.assertEqual(self.transport.uploads, [])

    def test_preflight_is_read_only_and_does_not_claim_write_access(self):
        self.add_receipt()
        result = self.driver.preflight()
        self.assertTrue(result["independent_download_metadata_verified"])
        self.assertFalse(result["writes_tested"])
        self.assertEqual(self.transport.uploads, [])

    def test_empty_folder_preflight_does_not_claim_metadata_readback(self):
        result = self.driver.preflight()
        self.assertTrue(result["library_bridge_listing_verified"])
        self.assertFalse(result["independent_download_metadata_verified"])
        self.assertFalse(result["writes_tested"])

    def test_private_work_directory_cannot_be_in_git_checkout(self):
        (self.root / ".git").mkdir()
        with self.assertRaisesRegex(ValueError, "outside every Git"):
            self.make_driver("inside-git")

    def test_expired_work_is_preserved_without_false_current_completion(self):
        self.add_receipt()
        result = self.driver.repair_research("2026-12-08")
        self.assertEqual(result["repaired_count"], 0)
        self.assertEqual(result["resume"]["plans"], [])
        self.assertEqual(self.transport.uploads, [])

    def test_scope_filter_repairs_only_matching_receipts(self):
        self.add_receipt("page 1")
        other = request("different scope page")
        other["identity"]["scope"] = "Other scope"
        raw = research.render(research.build(other))
        self.transport.add(research.digest(raw) + ".json", raw)
        result = self.driver.repair_research("2026-12-02", "example", "Synthetic Ontario flyer")
        self.assertEqual(result["repaired_count"], 1)
        self.assertEqual(len(self.transport.uploads), 1)
        self.assertEqual(result["resume"]["ignored"]["missing_readback"], 1)
        self.assertEqual(result["resume"]["pending_readbacks"], [])

    def test_mismatched_request_scope_fails_before_any_create(self):
        self.add_receipt()
        with self.assertRaisesRegex(pp.PersistenceError, "request_scope_mismatch"):
            self.driver.save_research(request(), "2026-12-02", "another retailer")
        self.assertEqual(self.transport.uploads, [])

    def test_recovery_records_are_rejected_in_research_folder(self):
        with self.assertRaisesRegex(pp.PersistenceError, "separate_parent_folder"):
            self.driver.recovery_history()
        self.assertEqual(self.transport.uploads, [])

    def test_recovery_record_save_and_fresh_complete_history(self):
        folder = "/Private"
        self.transport.folder = folder
        driver = self.make_driver("recovery", folder)
        last_success = "2026-12-02T12:00:00Z"
        record = {"format": recovery.INTENT_FORMAT, "repository": recovery.REPOSITORY,
            "workflow_id": recovery.WORKFLOW, "ref": "main", "recovery_key": recovery.recovery_key(last_success),
            "last_successful_acquisition_at": last_success, "prepared_at": TIME, "observed_runs_at": TIME,
            "observed_runs_sha256": "b" * 64, "latest_receipt_path": None,
            **{key: False for key in recovery.health.AUTHORITY}}
        raw = recovery.health.canonical(record)
        result = driver.save_recovery(raw)
        self.assertFalse(result["dispatch_authorized"])
        history = driver.recovery_history()
        rows = recovery.read_attempts(history["attempts_directory"], history["attempt_history"],
                                     datetime(2026, 12, 2, 18, tzinfo=timezone.utc))
        self.assertEqual(len(rows), 1)
        self.assertEqual(history["attempt_history"]["files"][0]["library_version_id"], "0")
        self.assertEqual(len(self.transport.uploads), 1)

    def test_empty_recovery_history_is_complete_real_listing(self):
        self.transport.folder = "/Private"
        result = self.make_driver("history", "/Private").recovery_history()
        self.assertEqual(result["record_count"], 0)
        self.assertTrue(result["attempt_history"]["listing_complete"])
        self.assertTrue(Path(result["attempt_history"]["evidence_ref"]).is_file())
        self.assertEqual(self.transport.uploads, [])

    def test_standalone_help_works_without_package_install_or_library_connection(self):
        source = Path(pp.__file__)
        standalone = self.root / "standalone"
        standalone.mkdir()
        (standalone / source.name).write_bytes(source.read_bytes())
        (standalone / "research_progress.py").write_bytes(Path(research.__file__).read_bytes())
        result = subprocess.run([sys.executable, "-I", str(standalone / source.name), "--help"],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("repair-research", result.stdout)


if __name__ == "__main__":
    unittest.main()

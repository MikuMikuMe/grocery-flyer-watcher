"""Synthetic local fixtures; none of these tests is a real provider readback."""
import copy
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr

from grocery_flyer_watch import research_progress as rp


def request():
    return {
        "identity": {
            "retailer_id": "example", "edition": {"starts_on": "2026-12-01", "ends_on": "2026-12-07"},
            "scope": "Example Ontario weekly in-store edition", "stage": "candidate_review", "unit": "candidate rows 1-3",
            "packet_sha256": "a" * 64, "candidate_sha256": "b" * 64,
        },
        "sources": [
            {"url": "https://example.invalid/packet.json", "content_sha256": "a" * 64,
             "observed_at": "2026-12-01T12:00:00Z", "evidence_ref": "synthetic-packet-read"},
            {"url": "https://example.invalid/candidates.json", "content_sha256": "b" * 64,
             "observed_at": "2026-12-01T12:00:00Z", "evidence_ref": "synthetic-candidate-read"},
        ],
        "disposition": "reviewed", "findings": ["Synthetic baseline has no authorized notification."],
        "next_work": {"stage": "source_inventory", "unit": "original page 1", "reason": "Verify original ad terms."},
        "recorded_at": "2026-12-01T12:01:00Z",
    }


class ResearchProgressTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.receipts = self.root / "receipts"

    def saved_fixture(self, payload=None, directory=None):
        """Simulate transport locally to test bytes, never actual savedness."""
        directory = directory or self.receipts
        result = rp.record(payload or request(), directory)
        original = Path(result["path"])
        downloaded = self.root / ("downloaded-" + original.name)
        downloaded.write_bytes(original.read_bytes())
        proof = rp.readback_manifest(original, downloaded, "synthetic-library-id", "synthetic-version-id",
                                     "2026-12-02T20:00:00Z")
        rp.create_only(original.with_name(original.stem + ".readback.json"), rp.render(proof))
        return result

    def test_resume_after_materialization_into_fresh_directory(self):
        result = self.saved_fixture()
        fresh = self.root / "fresh"
        fresh.mkdir()
        for source in self.receipts.iterdir():
            (fresh / source.name).write_bytes(source.read_bytes())
        out = rp.resume(fresh, "2026-12-02", "example", request()["identity"]["scope"], "a" * 64)
        plan = out["plans"][0]
        self.assertEqual(plan["reviewed_units"][0]["receipt_sha256"], result["receipt_sha256"])
        self.assertEqual(plan["next_work"][0]["unit"], "original page 1")
        self.assertFalse(plan["source_freshness_verified"])
        self.assertTrue(out["transport_evidence_required"])
        self.assertTrue(all(plan[key] is False for key in rp.SAFETY))

    def test_record_is_never_durable_proof(self):
        result = rp.record(request(), self.receipts)
        self.assertTrue(result["created"])
        self.assertFalse(result["durable_saved"])
        out = rp.resume(self.receipts, "2026-12-02")
        self.assertEqual(out["plans"], [])
        self.assertEqual(out["ignored"]["missing_readback"], 1)
        self.assertEqual(out["pending_readbacks"][0]["receipt_sha256"], result["receipt_sha256"])
        self.assertFalse(out["pending_readbacks"][0]["completion_counted"])

    def test_pending_readbacks_only_queue_matching_current_work(self):
        rp.record(request(), self.receipts)
        for kwargs in ({"retailer": "other"}, {"scope": "another scope"}, {"packet_sha256": "c" * 64}):
            with self.subTest(kwargs=kwargs):
                self.assertEqual(rp.resume(self.receipts, "2026-12-02", **kwargs)["pending_readbacks"], [])
        self.assertEqual(rp.resume(self.receipts, "2026-12-08")["pending_readbacks"], [])
        self.assertEqual(rp.resume(self.receipts, "2026-11-30")["pending_readbacks"], [])

    @unittest.skipUnless(hasattr(os, "setxattr"), "Library materializer attributes require xattrs")
    def test_materialized_version_zero_is_valid_and_identity_is_bound(self):
        downloaded = self.root / "provider.json"
        downloaded.write_bytes(b"provider bytes")
        os.setxattr(downloaded, "user.library-file-id", b"synthetic-provider-id")
        os.setxattr(downloaded, "user.library-file-version", b"0")
        self.assertEqual(rp.materialized_identity(downloaded, "synthetic-provider-id")["library_version_id"], "0")
        with self.assertRaisesRegex(ValueError, "file ID mismatch"):
            rp.materialized_identity(downloaded, "wrong-file")
        with self.assertRaisesRegex(ValueError, "version ID mismatch"):
            rp.materialized_identity(downloaded, "synthetic-provider-id", "1")
        for unresolved in (b"null", b"None", b"", b" null ", b"00", b"-1", b"1.0", b"version-0"):
            os.setxattr(downloaded, "user.library-file-version", unresolved)
            with self.assertRaises(ValueError):
                rp.materialized_identity(downloaded)

    def test_missing_provider_metadata_is_never_assumed_to_be_zero(self):
        downloaded = self.root / "unattributed.json"
        downloaded.write_bytes(b"bytes")
        with self.assertRaisesRegex(ValueError, "metadata missing"):
            rp.materialized_identity(downloaded, "known-id", "0")

    def test_strict_metadata_of_out_of_scope_or_expired_work_does_not_block_selection(self):
        self.saved_fixture()
        for as_of, kwargs in (("2026-12-08", {}), ("2026-11-30", {}),
                              ("2026-12-02", {"retailer": "other"})):
            with self.subTest(as_of=as_of, kwargs=kwargs):
                out = rp.resume(self.receipts, as_of, verify_library_metadata=True, **kwargs)
                self.assertEqual(out["plans"], [])

    @unittest.skipUnless(hasattr(os, "setxattr"), "Library materializer attributes require xattrs")
    def test_cli_materialized_readback_recovers_pending_unit_without_promoting_blocked(self):
        payload = request()
        payload["disposition"] = "blocked"
        result = rp.record(payload, self.receipts)
        original = Path(result["path"])
        downloaded = self.root / "fresh-download.json"
        downloaded.write_bytes(original.read_bytes())
        os.setxattr(downloaded, "user.library-file-id", b"synthetic-provider-id")
        os.setxattr(downloaded, "user.library-file-version", b"0")
        manifest = self.receipts / (result["receipt_sha256"] + ".readback.json")
        output = io.StringIO()
        with redirect_stdout(output):
            code = rp.main(["validate", str(original), "--readback", str(downloaded),
                            "--library-file-id", "synthetic-provider-id", "--readback-use-library-metadata",
                            "--readback-at", "2026-12-02T20:00:00Z", "--readback-manifest-out", str(manifest)])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(manifest.read_bytes())["library_version_id"], "0")
        self.assertFalse(json.loads(output.getvalue())["durable_saved"])
        for file, identity in ((original, b"synthetic-provider-id"), (manifest, b"synthetic-manifest-id")):
            os.setxattr(file, "user.library-file-id", identity)
            os.setxattr(file, "user.library-file-version", b"0")
        out = rp.resume(self.receipts, "2026-12-02", verify_library_metadata=True)
        self.assertEqual(out["pending_readbacks"], [])
        self.assertEqual(out["plans"][0]["reviewed_units"], [])
        self.assertEqual(len(out["plans"][0]["blocked_units"]), 1)
        self.assertTrue(all(out[key] is False for key in rp.SAFETY))
        os.setxattr(original, "user.library-file-id", b"different-provider-file")
        with self.assertRaisesRegex(ValueError, "file ID mismatch"):
            rp.resume(self.receipts, "2026-12-02", verify_library_metadata=True)

    def test_duplicate_unchanged_work_keeps_original_observation(self):
        first = rp.record(request(), self.receipts)
        again = request()
        again["recorded_at"] = "2026-12-02T12:01:00Z"
        for source in again["sources"]:
            source["observed_at"] = "2026-12-02T12:00:00Z"
            source["evidence_ref"] += "-again"
        second = rp.record(again, self.receipts)
        self.assertFalse(second["created"])
        self.assertEqual(first["receipt_sha256"], second["receipt_sha256"])
        self.assertEqual(second["recorded_at"], "2026-12-01T12:01:00Z")

    def test_same_immutable_work_conflicting_findings_rejected(self):
        rp.record(request(), self.receipts)
        changed = request()
        changed["findings"] = ["A contradictory decision about identical immutable inputs."]
        with self.assertRaisesRegex(ValueError, "conflicting results"):
            rp.record(changed, self.receipts)

    def test_corpus_conflict_detected_even_when_files_arrive_separately(self):
        first = self.saved_fixture()
        changed = request()
        changed["findings"] = ["Conflicting result from a separate writer."]
        raw = rp.render(rp.build(changed))
        (self.receipts / (rp.digest(raw) + ".json")).write_bytes(raw)
        with self.assertRaisesRegex(ValueError, "conflicting results"):
            rp.resume(self.receipts, "2026-12-02")
        self.assertTrue(Path(first["path"]).exists())

    def test_changed_source_bytes_create_new_work_version(self):
        first = request()
        first["identity"]["packet_sha256"] = first["identity"]["candidate_sha256"] = None
        self.saved_fixture(first)
        changed = copy.deepcopy(first)
        changed["sources"][0]["content_sha256"] = "c" * 64
        changed["sources"][0]["observed_at"] = "2026-12-02T12:00:00Z"
        changed["recorded_at"] = "2026-12-02T12:01:00Z"
        changed["disposition"] = "blocked"
        changed["findings"] = ["Changed source is now ambiguous."]
        changed["next_work"] = {"stage": changed["identity"]["stage"], "unit": changed["identity"]["unit"],
                                "reason": "Resolve changed source ambiguity."}
        self.saved_fixture(changed)
        out = rp.resume(self.receipts, "2026-12-02")["plans"][0]
        self.assertEqual(out["older_unit_versions"], 1)
        self.assertEqual(out["reviewed_units"], [])
        self.assertEqual(out["blocked_units"][0]["unit"], changed["identity"]["unit"])
        self.assertEqual(out["next_work"][0]["unit"], changed["identity"]["unit"])

    def test_conflicting_simultaneous_source_versions_fail_closed(self):
        first = request()
        first["identity"]["packet_sha256"] = first["identity"]["candidate_sha256"] = None
        self.saved_fixture(first)
        changed = copy.deepcopy(first)
        changed["sources"][0]["content_sha256"] = "c" * 64
        self.saved_fixture(changed)
        with self.assertRaisesRegex(ValueError, "ambiguous source versions"):
            rp.resume(self.receipts, "2026-12-02")

    def test_stale_and_future_editions_are_excluded(self):
        self.saved_fixture()
        expired = rp.resume(self.receipts, "2026-12-08")
        future = rp.resume(self.receipts, "2026-11-30")
        self.assertEqual(expired["plans"], [])
        self.assertEqual(expired["ignored"]["expired"], 1)
        self.assertEqual(future["plans"], [])
        self.assertEqual(future["ignored"]["future"], 1)

    def test_exact_scope_and_packet_filters(self):
        self.saved_fixture()
        for kwargs in ({"retailer": "other"}, {"scope": "different channel"}, {"packet_sha256": "c" * 64}):
            with self.subTest(kwargs=kwargs):
                out = rp.resume(self.receipts, "2026-12-02", **kwargs)
                self.assertEqual(out["plans"], [])
                self.assertEqual(out["ignored"]["scope_mismatch"], 1)

    def test_packet_variants_are_separate_contexts_not_assumed_equivalent(self):
        self.saved_fixture()
        changed = request()
        changed["identity"]["packet_sha256"] = changed["sources"][0]["content_sha256"] = "c" * 64
        self.saved_fixture(changed)
        out = rp.resume(self.receipts, "2026-12-02")
        self.assertTrue(out["multiple_contexts"])
        self.assertEqual(len(out["plans"]), 2)

    def test_completed_next_unit_is_not_repeated(self):
        self.saved_fixture()
        next_request = request()
        next_request["identity"].update(stage="source_inventory", unit="original page 1")
        next_request["next_work"] = {"stage": "source_inventory", "unit": "original page 2", "reason": "Next page."}
        self.saved_fixture(next_request)
        out = rp.resume(self.receipts, "2026-12-02")["plans"][0]
        self.assertEqual([x["unit"] for x in out["next_work"]], ["original page 2"])
        self.assertEqual(len(out["reviewed_units"]), 2)

    def test_local_file_cannot_be_its_own_readback(self):
        result = rp.record(request(), self.receipts)
        with self.assertRaisesRegex(ValueError, "distinct"):
            rp.readback_manifest(result["path"], result["path"], "id", "version", "2026-12-02T20:00:00Z")

    def test_readback_mismatch_and_corrupt_manifest_are_rejected(self):
        result = rp.record(request(), self.receipts)
        wrong = self.root / "wrong.json"
        wrong.write_bytes(b"{}")
        with self.assertRaisesRegex(ValueError, "bytes differ"):
            rp.readback_manifest(result["path"], wrong, "id", "version", "2026-12-02T20:00:00Z")
        self.saved_fixture()
        manifest_path = Path(result["path"]).with_name(result["receipt_sha256"] + ".readback.json")
        manifest = json.loads(manifest_path.read_bytes())
        manifest["receipt_sha256"] = "c" * 64
        manifest_path.write_bytes(rp.render(manifest))
        with self.assertRaisesRegex(ValueError, "readback hash mismatch"):
            rp.resume(self.receipts, "2026-12-02")

    def test_corrupted_receipt_filename_and_orphan_manifest_rejected(self):
        result = self.saved_fixture()
        Path(result["path"]).write_bytes(b"{}\n")
        with self.assertRaisesRegex(ValueError, "filename hash"):
            rp.resume(self.receipts, "2026-12-02")
        Path(result["path"]).unlink()
        with self.assertRaisesRegex(ValueError, "orphan"):
            rp.resume(self.receipts, "2026-12-02")

    def test_no_effect_or_coverage_flags_can_be_elevated(self):
        for key in rp.SAFETY:
            receipt = rp.build(request())
            receipt[key] = True
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "cannot authorize"):
                rp.validate(receipt)

    def test_unsafe_or_contradictory_requests_rejected(self):
        variants = []
        value = request(); value["identity"]["stage"] = "send_started"; variants.append(value)
        value = request(); value["identity"]["edition"]["ends_on"] = "2026-11-30"; variants.append(value)
        value = request(); value["identity"]["candidate_sha256"] = None; variants.append(value)
        value = request(); value["sources"][0]["content_sha256"] = "c" * 64; variants.append(value)
        value = request(); value["sources"][0]["content_sha256"] = None; variants.append(value)
        value = request(); value["sources"][0]["url"] = "https://user:secret@example.invalid"; variants.append(value)
        value = request(); value["recorded_at"] = "2026-12-01T11:00:00Z"; variants.append(value)
        value = request(); value["recorded_at"] = "2026-12-01T12:01:00"; variants.append(value)
        value = request(); value["disposition"] = "blocked"; value["next_work"] = None; variants.append(value)
        value = request(); value["next_work"].update(stage=value["identity"]["stage"], unit=value["identity"]["unit"]); variants.append(value)
        value = request(); value["checkpoint_sequence"] = 37; variants.append(value)
        for i, value in enumerate(variants):
            with self.subTest(i=i), self.assertRaises((ValueError, TypeError)):
                rp.build(value)

    def test_private_output_inside_git_checkout_refused(self):
        repo = self.root / "checkout"
        (repo / ".git").mkdir(parents=True)
        with self.assertRaisesRegex(ValueError, "outside every Git"):
            rp.record(request(), repo / "data")

    def test_missing_history_directory_is_not_a_successful_empty_resume(self):
        with self.assertRaisesRegex(ValueError, "freshly materialized"):
            rp.resume(self.root / "missing", "2026-12-02")

    def test_standalone_cli_runs_without_package_bootstrap(self):
        request_path = self.root / "request.json"
        request_path.write_bytes(rp.render(request()))
        run = subprocess.run([sys.executable, "-I", rp.__file__, "record", str(request_path),
                              "--output-dir", str(self.receipts)], cwd=self.root,
                             capture_output=True, text=True, timeout=10)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertFalse(json.loads(run.stdout)["durable_saved"])

    def test_duplicate_json_fields_and_noncanonical_receipts_rejected(self):
        with self.assertRaisesRegex(ValueError, "duplicate JSON"):
            rp.decode(b'{"x":1,"x":2}')
        with self.assertRaisesRegex(ValueError, "not canonical"):
            rp.parse(json.dumps(rp.build(request())).encode())

    def test_cli_record_validate_readback_resume_and_error_exit(self):
        request_path = self.root / "request.json"
        request_path.write_bytes(rp.render(request()))
        def call(argv):
            output, error = io.StringIO(), io.StringIO()
            with redirect_stdout(output), redirect_stderr(error):
                code = rp.main(argv)
            return code, json.loads(output.getvalue() or error.getvalue())
        code, result = call(["record", str(request_path), "--output-dir", str(self.receipts)])
        self.assertEqual(code, 0)
        downloaded = self.root / "downloaded.json"
        downloaded.write_bytes(Path(result["path"]).read_bytes())
        proof_path = self.receipts / (result["receipt_sha256"] + ".readback.json")
        code, verified = call(["validate", result["path"], "--readback", str(downloaded),
                              "--library-file-id", "synthetic-id", "--library-version-id", "synthetic-version",
                              "--readback-at", "2026-12-02T20:00:00Z", "--readback-manifest-out", str(proof_path)])
        self.assertEqual(code, 0)
        self.assertTrue(verified["byte_integrity_verified"])
        self.assertFalse(verified["durable_saved"])
        code, out = call(["resume", "--receipt-dir", str(self.receipts), "--as-of", "2026-12-02"])
        self.assertEqual(code, 0)
        self.assertEqual(out["plans"][0]["next_work"][0]["unit"], "original page 1")
        code, error = call(["validate", result["path"], "--readback", str(downloaded)])
        self.assertEqual(code, 2)
        self.assertIn("all readback options", error["error"])


if __name__ == "__main__":
    unittest.main()

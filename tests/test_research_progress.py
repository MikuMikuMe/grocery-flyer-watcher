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
from datetime import datetime, timedelta

from grocery_flyer_watch import research_progress as rp
from grocery_flyer_watch import source_artifacts as sa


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


@unittest.skipUnless(hasattr(os, "setxattr"), "Synthetic Library metadata fixtures require xattrs")
class BoundedReviewPlanTests(unittest.TestCase):
    """Every receipt/materializer attribute below is an offline synthetic fixture."""
    SCOPE = "Example Ontario weekly; local applicability pending"
    NOW = "2026-12-02T18:00:00Z"

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.receipts = self.root / "receipts"
        self.receipts.mkdir()
        self.manifest_path, self.manifest = self.make_manifest()

    def make_manifest(self, count=19, starts="2026-12-01", ends="2026-12-07", changed=()):
        archive = "https://flyers.smartcanucks.ca/canada/food-basics-flyer-december-1-to-7"
        pages = []
        for n in range(1, count + 1):
            content_hash = rp.digest(f"synthetic page {n}, version {n in changed}".encode())
            pages.append({"page_number": n,
                          "source_url": "https://flyers.smartcanucks.ca/uploads/pages/123/food-basics-flyer-december-1-to-7-" + str(n) + ".jpg",
                          "acquisition": {"acquired_at": "2026-12-02T16:00:00Z", "content_sha256": content_hash,
                                          "byte_count": 30, "media_type": "image/jpeg",
                                          "artifact": {"run_id": "100", "run_attempt": 1,
                                                       "name": sa.artifact_name("100", 1),
                                                       "member": sa.member_name(n, content_hash)}}})
        manifest = {"format": "external-original-page-manifest-v2", "retailer_id": "food-basics",
                    "edition": {"starts_on": starts, "ends_on": ends}, "archive_url": archive,
                    "inventory_url": archive + "/all", "inventory_sha256": "a" * 64,
                    "inventory_observed_at": "2026-12-02T16:00:00Z", "recorded_at": "2026-12-02T16:00:00Z",
                    "page_count": count, "pages": pages,
                    "bundle": {"run_id": "100", "run_attempt": 1, "name": sa.artifact_name("100", 1),
                               "pages": list(range(1, count + 1))}, **dict.fromkeys(sa.AUTHORITY, False)}
        return self.write_manifest(manifest), manifest

    def write_manifest(self, manifest):
        raw = sa.canonical(sa.validate_value(manifest))
        path = self.root / (sa.digest(raw) + ".json")
        path.write_bytes(raw)
        return path

    def payload(self, stage, unit, numbers=(), *, disposition="reviewed", at="2026-12-02T17:01:00Z", ref="first-read"):
        sources = [{"url": self.manifest["pages"][n-1]["source_url"],
                    "content_sha256": self.manifest["pages"][n-1]["acquisition"]["content_sha256"],
                    "observed_at": at, "evidence_ref": ref + "-" + str(n)} for n in numbers]
        if not sources:
            sources = [{"url": "https://example.invalid/applicability", "content_sha256": "b" * 64,
                        "observed_at": at, "evidence_ref": "synthetic-market-read"}]
        return {"identity": {"retailer_id": "food-basics", "edition": dict(self.manifest["edition"]),
                             "scope": self.SCOPE, "stage": stage, "unit": unit,
                             "packet_sha256": None, "candidate_sha256": None},
                "sources": sources, "disposition": disposition,
                "findings": ["Synthetic unit observation only; no downstream authority."],
                "next_work": {"stage": "source_inventory", "unit": "next actual unit",
                              "reason": "Continue actual source work."}, "recorded_at": at}

    def save(self, payload, *, pending=False):
        result = rp.record(payload, self.receipts)
        original = Path(result["path"])
        ident = "synthetic-" + result["receipt_sha256"]
        os.setxattr(original, "user.library-file-id", ident.encode())
        os.setxattr(original, "user.library-file-version", b"0")
        if pending:
            return result
        downloaded = self.root / ("downloaded-" + original.name)
        downloaded.write_bytes(original.read_bytes())
        readback_at = (rp.instant(payload["recorded_at"]) + timedelta(minutes=1)).isoformat()
        proof = rp.readback_manifest(original, downloaded, ident, "0", readback_at)
        target = original.with_name(original.stem + ".readback.json")
        rp.create_only(target, rp.render(proof))
        os.setxattr(target, "user.library-file-id", ("synthetic-manifest-" + original.stem).encode())
        os.setxattr(target, "user.library-file-version", b"0")
        return result

    def market(self, disposition="blocked", unit="market-applicability"):
        self.save(self.payload("source_inventory", unit, disposition=disposition))

    def inventory(self, *numbers):
        for n in numbers:
            self.save(self.payload("source_inventory", f"original-page-{n:02d}-inventory", [n]))

    def omission(self, *numbers, ref="distinct-second-read", at="2026-12-02T17:20:00Z"):
        for n in numbers:
            self.save(self.payload("omission_review", f"original-page-{n:02d}-distinct-omission-review", [n], ref=ref, at=at))

    def plan(self, **kwargs):
        return rp.plan_review(self.receipts, kwargs.pop("manifest", self.manifest_path),
                              kwargs.pop("as_of", "2026-12-02"), self.SCOPE,
                              now=kwargs.pop("now", self.NOW), **kwargs)

    def test_early_market_attempt_then_default_four_page_chunk(self):
        first = self.plan()
        self.assertEqual(first["action"], "review_market_applicability")
        self.assertEqual(first["units"][0]["unit"], "market-applicability")
        self.market(unit="kingston-local-archive-variant-match")
        self.inventory(2, 5, 19)
        result = self.plan()
        self.assertEqual(result["pages"], [1, 3, 4, 6])
        self.assertEqual(result["observed_page_count"], 19)
        self.assertEqual(result["inventory_units_recorded"], [2, 5, 19])
        self.assertEqual(result["market_work_status"], "blocked")
        self.assertTrue(result["library_metadata_verified"])
        self.assertFalse(result["source_bytes_verified"])
        self.assertTrue(all(result[key] is False for key in rp.SAFETY))

    def test_new_inventory_count_and_context_do_not_reuse_old_edition(self):
        self.market("reviewed")
        self.inventory(1, 2, 3)
        old_files = {p.name: p.read_bytes() for p in self.receipts.iterdir()}
        other, _ = self.make_manifest(count=20, starts="2026-12-08", ends="2026-12-14")
        result = self.plan(manifest=other, as_of="2026-12-08", now="2026-12-08T18:00:00Z")
        self.assertEqual(result["observed_page_count"], 20)
        self.assertEqual(result["inventory_units_recorded"], [])
        self.assertEqual(result["action"], "review_market_applicability")
        self.assertEqual(old_files, {p.name: p.read_bytes() for p in self.receipts.iterdir()})

    def test_expired_and_future_manifests_never_plan_old_pages(self):
        self.market()
        self.inventory(1)
        for as_of, now, status in [("2026-12-08", "2026-12-08T18:00:00Z", "expired"),
                                   ("2026-11-30", "2026-11-30T18:00:00Z", "future")]:
            with self.subTest(status=status):
                result = self.plan(as_of=as_of, now=now)
                self.assertEqual(result["action"], "discover_current_edition")
                self.assertEqual(result["edition_status"], status)
                self.assertEqual(result["pages"], [])

    def test_changed_bytes_require_only_changed_logical_unit_again(self):
        self.market()
        self.inventory(1, 2, 3, 4)
        changed, _ = self.make_manifest(changed={2})
        result = self.plan(manifest=changed)
        self.assertEqual(result["inventory_units_recorded"], [1, 3, 4])
        self.assertEqual(result["pages"], [2, 5, 6, 7])

    def test_logical_pages_use_manifest_order_and_do_not_transfer_between_variants(self):
        self.manifest_path, self.manifest = self.make_manifest(count=20)
        self.manifest["format"] = sa.FORMAT
        self.manifest["page_numbering"] = "observed_inventory_order"
        self.manifest["pages"][0]["source_url"] = self.manifest["pages"][0]["source_url"].replace("-1.jpg", "-21.jpg")
        self.manifest_path = self.write_manifest(self.manifest)
        self.market()
        self.inventory(1)
        self.assertEqual(self.plan()["pages"], [2, 3, 4, 5])
        variant = copy.deepcopy(self.manifest)
        for page in variant["pages"]:
            page["source_url"] = page["source_url"].replace("/123/", "/456/")
        result = self.plan(manifest=self.write_manifest(variant))
        self.assertEqual(result["inventory_units_recorded"], [])
        self.assertEqual(result["pages"], [1, 2, 3, 4])

    def test_aggregate_packet_and_blocked_work_never_count_as_page_inventory(self):
        self.market()
        self.save(self.payload("source_inventory", "original-pages-01-through-05-inventory", [1, 2, 3, 4, 5]))
        blocked = self.payload("source_inventory", "original-page-01-inventory", [1], disposition="blocked")
        self.save(blocked)
        packet = self.payload("source_inventory", "original-page-02-inventory", [2])
        packet["identity"].update(packet_sha256="c" * 64, candidate_sha256="d" * 64)
        packet["sources"] += [{"url": "https://example.invalid/" + name, "content_sha256": hash_,
                               "observed_at": packet["recorded_at"], "evidence_ref": "synthetic"}
                              for name, hash_ in [("packet", "c" * 64), ("candidate", "d" * 64)]]
        self.save(packet)
        result = self.plan()
        self.assertEqual(result["inventory_units_recorded"], [])
        self.assertEqual(result["pages"], [1, 2, 3, 4])

    def test_omission_is_a_distinct_later_read_after_full_inventory(self):
        self.manifest_path, self.manifest = self.make_manifest(count=3)
        self.market("reviewed")
        self.inventory(1, 2, 3)
        self.omission(1)
        self.omission(2, ref="first-read")
        self.omission(3, at="2026-12-02T17:00:00Z")
        result = self.plan()
        self.assertEqual(result["stage"], "omission_review")
        self.assertEqual(result["pages"], [2, 3])
        self.assertEqual(result["omission_units_recorded"], [1])
        self.assertIsNotNone(result["units"][0]["prior_inventory_receipt_sha256"])

    def test_full_inventory_and_omission_precede_baseline_value(self):
        self.manifest_path, self.manifest = self.make_manifest(count=3)
        self.market("reviewed")
        self.inventory(1, 2, 3)
        self.omission(1, 2, 3)
        self.assertEqual(self.plan()["action"], "review_baseline_value")
        self.save(self.payload("baseline_value", "edition-baseline-value", [1, 2, 3], at="2026-12-02T17:40:00Z"))
        result = self.plan()
        self.assertEqual(result["action"], "apply_existing_quality_protocol")
        self.assertTrue(all(result[key] is False for key in rp.SAFETY))

    def test_partial_baseline_marker_does_not_complete_full_edition_assessment(self):
        self.manifest_path, self.manifest = self.make_manifest(count=3)
        self.market("reviewed")
        self.inventory(1, 2, 3)
        self.omission(1, 2, 3)
        self.save(self.payload("baseline_value", "edition-baseline-value", [1]))
        self.assertEqual(self.plan()["action"], "review_baseline_value")

    def test_blocked_market_is_not_repeated_without_new_evidence(self):
        self.manifest_path, self.manifest = self.make_manifest(count=3)
        self.market()
        self.inventory(1, 2, 3)
        self.omission(1, 2, 3)
        result = self.plan()
        self.assertEqual(result["action"], "blocked_market_applicability")
        self.assertEqual(result["units"], [])

    def test_newer_blocked_market_alias_cannot_hide_behind_old_reviewed_work(self):
        self.manifest_path, self.manifest = self.make_manifest(count=1)
        self.market("reviewed", unit="kingston-local-archive-variant-match")
        self.save(self.payload("source_inventory", "market-applicability", disposition="blocked",
                               at="2026-12-02T17:10:00Z"))
        self.inventory(1)
        self.omission(1)
        result = self.plan()
        self.assertEqual(result["market_work_status"], "blocked")
        self.assertEqual(result["action"], "blocked_market_applicability")

    def test_read_save_budget_and_local_expiry_bound_the_chunk(self):
        self.market()
        self.assertEqual(self.plan(max_pages=5, budget_seconds=720)["pages"], [1, 2, 3, 4, 5])
        self.assertEqual(self.plan(budget_seconds=300)["pages"], [1])
        self.assertEqual(self.plan(budget_seconds=210)["action"], "save_and_stop")
        result = self.plan(as_of="2026-12-07", now="2026-12-08T04:59:00Z")
        self.assertEqual(result["effective_budget_seconds"], 60)
        self.assertEqual(result["action"], "save_and_stop")
        for kwargs in ({"max_pages": 6}, {"max_pages": True}, {"budget_seconds": 1801},
                       {"seconds_per_page": 0}, {"save_reserve_seconds": 0}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                self.plan(**kwargs)

    def test_now_must_use_kingston_date_and_no_future_acquisition(self):
        with self.assertRaisesRegex(ValueError, "Kingston date"):
            self.plan(as_of="2026-12-03", now="2026-12-03T04:30:00Z")
        result = self.plan(now="2026-12-03T04:30:00Z")
        self.assertEqual(result["as_of"], "2026-12-02")
        with self.assertRaisesRegex(ValueError, "acquisition timestamp is in the future"):
            self.plan(now="2026-12-02T15:59:00Z")

    def test_six_hour_freshness_is_explicit_without_erasing_completed_units(self):
        self.market()
        self.inventory(1)
        result = self.plan(now="2026-12-02T23:00:00Z")
        self.assertEqual(result["acquisition_freshness"], "stale")
        self.assertEqual(result["quality_revalidation_pages"], list(range(1, 20)))
        self.assertEqual(result["inventory_units_recorded"], [1])
        self.assertFalse(result["source_freshness_verified"])

    def test_pending_readbacks_and_unrelated_corruption_fail_closed(self):
        self.save(self.payload("source_inventory", "original-page-01-inventory", [1]), pending=True)
        result = self.plan()
        self.assertEqual(result["action"], "repair_pending_readbacks")
        self.assertEqual(result["pages"], [])
        (self.receipts / "unrelated.json").write_text("{}")
        with self.assertRaisesRegex(ValueError, "unexpected receipt file"):
            self.plan()

    def test_metadata_manifest_hash_and_legacy_partial_handoff_are_checked(self):
        saved = self.save(self.payload("source_inventory", "market-applicability"))
        os.removexattr(saved["path"], "user.library-file-version")
        with self.assertRaisesRegex(ValueError, "metadata missing"):
            self.plan()
        os.setxattr(saved["path"], "user.library-file-version", b"0")
        legacy = copy.deepcopy(self.manifest)
        legacy["format"] = sa.LEGACY_FORMAT
        legacy["bundle"]["pages"] = [1]
        for page in legacy["pages"][1:]:
            page["acquisition"] = None
        result = self.plan(manifest=self.write_manifest(legacy))
        self.assertEqual(result["action"], "obtain_complete_source_handoff")
        self.manifest_path.write_bytes(self.manifest_path.read_bytes() + b" ")
        with self.assertRaisesRegex(ValueError, "digest_mismatch"):
            self.plan()

    def test_standalone_isolated_planner_loads_adjacent_pinned_helper(self):
        self.market()
        standalone = self.root / "helpers"
        standalone.mkdir()
        (standalone / "research_progress.py").write_bytes(Path(rp.__file__).read_bytes())
        (standalone / "source_artifacts.py").write_bytes(Path(sa.__file__).read_bytes())
        run = subprocess.run([sys.executable, "-I", str(standalone / "research_progress.py"), "plan-review",
                              "--receipt-dir", str(self.receipts), "--manifest", str(self.manifest_path),
                              "--as-of", "2026-12-02", "--scope", self.SCOPE, "--now", self.NOW],
                             cwd=self.root, capture_output=True, text=True, timeout=10)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(json.loads(run.stdout)["pages"], [1, 2, 3, 4])


if __name__ == "__main__":
    unittest.main()

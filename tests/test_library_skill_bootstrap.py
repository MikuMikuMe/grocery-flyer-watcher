"""Exercise cloud skill bootstrap with synthetic resources, never live providers."""

import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
PACKAGE = "skill://synthetic-provider/library"
HELPERS = ("library_hosted_apps.py", "library_file_transfer.py", "library_download.py", "library_upload.py")
NODE_HARNESS = r"""
const fs = require('node:fs');
const cp = require('node:child_process');
const request = JSON.parse(fs.readFileSync(process.argv[1], 'utf8'));
const source = fs.readFileSync(process.argv[2], 'utf8');
const calls = [];
let executions = 0;
let maxCommandBytes = 0;
const tools = {
  skills__list: async () => { throw new Error('Synthetic catalog unavailable'); },
  skills__read: async args => {
    calls.push(args);
    const resource = args.resource || request.main;
    const page = request.pages[resource]?.[args.cursor || ''];
    if (!page || page.throw) throw new Error('Synthetic source unavailable');
    return page;
  },
  exec_command: async args => {
    executions += 1;
    maxCommandBytes = Math.max(maxCommandBytes, Buffer.byteLength(args.cmd, 'utf8'));
    const result = cp.spawnSync('bash', ['-c', args.cmd], { encoding: 'utf8', timeout: 5000 });
    return { exit_code: result.status, output: result.stdout };
  },
};
if (request.missing) delete tools[request.missing];
(async () => {
  try {
    const bootstrap = new Function('tools', source)(tools);
    const result = await bootstrap(request.options);
    process.stdout.write(JSON.stringify({ result, calls, executions, maxCommandBytes }));
  } catch (error) {
    process.stdout.write(JSON.stringify({ error: error.message, calls, executions, maxCommandBytes }));
  }
})();
"""


@unittest.skipUnless(shutil.which("node"), "Cloud bootstrap tests need Node.js")
class LibrarySkillBootstrapTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.main = PACKAGE + "/SKILL.md"
        self.contents = {"SKILL.md": "# Synthetic Library skill\n"}
        self.contents.update({"scripts/" + name: "# Synthetic helper — café\nTEXT = '$(not_a_command)'\n"
                              for name in HELPERS})
        self.request = {"main": self.main, "options": {"package": PACKAGE, "work_dir": str(self.root / "private")},
                        "pages": {PACKAGE + "/" + path: {"": {"resource": PACKAGE + "/" + path,
                                  "contents": text, "next_cursor": None}}
                                  for path, text in self.contents.items()}}

    def run_bootstrap(self):
        request = self.root / "request.json"
        request.write_text(json.dumps(self.request), encoding="utf-8")
        result = subprocess.run(["node", "-e", NODE_HARNESS, str(request),
                                 str(ROOT / "automation/library_skill_bootstrap.js")],
                                capture_output=True, text=True, timeout=15, check=True)
        return json.loads(result.stdout)

    def test_direct_resolution_succeeds_with_unavailable_catalog_and_preserves_exact_bytes(self):
        observed = self.run_bootstrap()
        self.assertNotIn("error", observed)
        self.assertGreaterEqual(observed["executions"], 3)
        receipt = observed["result"]
        root = Path(receipt["skill_root"])
        for relative, contents in self.contents.items():
            self.assertEqual((root / relative).read_bytes(), contents.encode())
            self.assertEqual(receipt["resource_sha256"][relative], hashlib.sha256(contents.encode()).hexdigest())
        self.assertEqual(receipt["preflight_status"], "not_executed")
        self.assertEqual(receipt["bridge_availability"], "unknown_not_tested")
        self.assertIs(receipt["provider_writes"], False)
        self.assertIs(receipt["publication_authorized"], False)
        self.assertIs(receipt["gmail_authorized"], False)
        self.assertEqual(observed["calls"][0], {"package": PACKAGE})

    def test_real_sized_resources_never_enter_one_oversized_shell_argument(self):
        resource = PACKAGE + "/scripts/library_download.py"
        contents = "# Synthetic resource larger than the current complete skill\n" + "x" * 155000
        self.request["pages"][resource][""]["contents"] = contents
        result = self.run_bootstrap()
        self.assertNotIn("error", result)
        self.assertLess(result["maxCommandBytes"], 100000)
        root = Path(result["result"]["skill_root"])
        self.assertEqual((root / "scripts/library_download.py").read_bytes(), contents.encode())
        self.assertFalse((root / ".resource-payload.json").exists())

    def test_large_multibyte_content_is_preserved_across_chunk_boundaries(self):
        resource = PACKAGE + "/scripts/library_upload.py"
        contents = "# Synthetic Unicode resource\n" + "漢字🌷\\\"" * 15000
        self.request["pages"][resource][""]["contents"] = contents
        result = self.run_bootstrap()
        self.assertNotIn("error", result)
        self.assertLess(result["maxCommandBytes"], 100000)
        root = Path(result["result"]["skill_root"])
        self.assertEqual((root / "scripts/library_upload.py").read_bytes(), contents.encode())

    def test_all_resource_pages_are_copied_including_main(self):
        for resource, pages in self.request["pages"].items():
            text = pages[""]["contents"]
            pages[""] = {"resource": resource, "contents": text[:8], "next_cursor": "opaque-next"}
            pages["opaque-next"] = {"resource": resource, "contents": text[8:], "next_cursor": None}
        result = self.run_bootstrap()
        self.assertNotIn("error", result)
        self.assertEqual(len(result["calls"]), 10)
        root = Path(result["result"]["skill_root"])
        for relative, contents in self.contents.items():
            self.assertEqual((root / relative).read_bytes(), contents.encode())

    def test_alias_resolves_then_helpers_use_actual_canonical_resource(self):
        self.request["options"]["package"] = "supplied-alias/library"
        result = self.run_bootstrap()
        self.assertNotIn("error", result)
        self.assertEqual(result["calls"][0]["package"], "supplied-alias/library")
        self.assertTrue(all(call["package"] == PACKAGE for call in result["calls"][1:]))

    def test_missing_read_action_is_explicit_and_does_not_execute(self):
        self.request["missing"] = "skills__read"
        result = self.run_bootstrap()
        self.assertEqual(result["error"], "library_skill_read_action_unavailable")
        self.assertEqual(result["executions"], 0)

    def test_missing_executor_is_explicit(self):
        self.request["missing"] = "exec_command"
        result = self.run_bootstrap()
        self.assertEqual(result["error"], "library_skill_executor_unavailable")
        self.assertEqual(result["executions"], 0)

    def test_failed_main_read_does_not_use_cached_or_reconstructed_helpers(self):
        self.request["pages"][self.main][""] = {"throw": True}
        result = self.run_bootstrap()
        self.assertEqual(result["error"], "library_skill_resource_read_failed")
        self.assertEqual(result["executions"], 0)

    def test_failed_helper_read_prevents_all_materialization(self):
        self.request["pages"][PACKAGE + "/scripts/library_upload.py"][""] = {"throw": True}
        result = self.run_bootstrap()
        self.assertEqual(result["error"], "library_skill_resource_read_failed")
        self.assertEqual(result["executions"], 0)

    def test_wrong_main_skill_is_rejected(self):
        self.request["pages"][self.main][""]["resource"] = "skill://synthetic-provider/unrelated/SKILL.md"
        result = self.run_bootstrap()
        self.assertEqual(result["error"], "library_skill_main_resource_mismatch")
        self.assertEqual(result["executions"], 0)

    def test_resource_identity_cannot_change_between_pages(self):
        resource = PACKAGE + "/scripts/library_download.py"
        self.request["pages"][resource][""]["next_cursor"] = "next"
        self.request["pages"][resource]["next"] = {"resource": resource + ".changed", "contents": "tail"}
        result = self.run_bootstrap()
        self.assertEqual(result["error"], "library_skill_resource_changed")
        self.assertEqual(result["executions"], 0)

    def test_repeated_cursor_prevents_partial_materialization(self):
        resource = PACKAGE + "/scripts/library_download.py"
        self.request["pages"][resource][""]["next_cursor"] = "repeat"
        self.request["pages"][resource]["repeat"] = {"resource": resource, "contents": "tail", "next_cursor": "repeat"}
        result = self.run_bootstrap()
        self.assertEqual(result["error"], "library_skill_cursor_invalid")
        self.assertEqual(result["executions"], 0)

    def test_git_checkout_is_rejected_before_source_files_are_written(self):
        parent = self.root / "checkout"
        parent.mkdir()
        (parent / ".git").write_text("synthetic git worktree pointer")
        self.request["options"]["work_dir"] = str(parent / "private")
        result = self.run_bootstrap()
        self.assertEqual(result["error"], "library_skill_materialization_failed")
        self.assertFalse((parent / "private").exists())

    def test_symlink_work_directory_is_rejected(self):
        target = self.root / "target"
        target.mkdir()
        link = self.root / "link"
        link.symlink_to(target, target_is_directory=True)
        self.request["options"]["work_dir"] = str(link)
        result = self.run_bootstrap()
        self.assertEqual(result["error"], "library_skill_materialization_failed")
        self.assertEqual(list(target.iterdir()), [])


if __name__ == "__main__":
    unittest.main()

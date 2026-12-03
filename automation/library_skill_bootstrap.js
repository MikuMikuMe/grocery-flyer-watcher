// Evaluate only the current Git-blob-verified source with new Function("tools", source)(tools).
// This copies live authenticated skill resources verbatim; it contains no Library implementation.
const helperNames = [
  "library_hosted_apps.py", "library_file_transfer.py",
  "library_download.py", "library_upload.py",
];
const pageLimit = 100;
const sourceLimit = 2 * 1024 * 1024;

function blocked(code) { throw new Error(code); }

async function readResource(packageName, resource) {
  let contents = "";
  let cursor;
  let identity = resource;
  const seen = new Set();
  for (let count = 0; count < pageLimit; count += 1) {
    let page;
    try {
      page = await tools.skills__read({
        package: packageName, ...(resource ? { resource } : {}),
        ...(cursor ? { cursor } : {}),
      });
    } catch { blocked("library_skill_resource_read_failed"); }
    if (!page || page.isError === true || typeof page.resource !== "string" ||
        typeof page.contents !== "string") blocked("library_skill_resource_invalid");
    identity = identity || page.resource;
    if (page.resource !== identity) blocked("library_skill_resource_changed");
    contents += page.contents;
    if (contents.length > sourceLimit) blocked("library_skill_resource_too_large");
    cursor = page.next_cursor;
    if (cursor == null) {
      if (!contents.trim()) blocked("library_skill_resource_empty");
      return { resource: identity, contents };
    }
    if (typeof cursor !== "string" || !cursor || seen.has(cursor)) {
      blocked("library_skill_cursor_invalid");
    }
    seen.add(cursor);
  }
  blocked("library_skill_page_limit");
}

const quote = value => "'" + value.replace(/'/g, "'\\''") + "'";

async function executeLocal(launcher, payload) {
  const command = `python3 -I -S -c ${quote(launcher.join("\n"))} <<'LIBRARY_SKILL_PAYLOAD'\n${JSON.stringify(payload)}\nLIBRARY_SKILL_PAYLOAD`;
  // A shell -c argument has its own OS size limit even when total ARG_MAX is larger.
  if (command.length > 24000) blocked("library_skill_command_too_large");
  let result;
  try {
    result = await tools.exec_command({ cmd: command, login: false, yield_time_ms: 1000, max_output_tokens: 3000 });
  } catch { blocked("library_skill_materialization_outcome_unknown"); }
  if (result?.session_id != null) {
    if (typeof tools.write_stdin !== "function") blocked("library_skill_materialization_outcome_unknown");
    const session = result.session_id;
    let output = result.output || "";
    for (let attempts = 0; result.session_id != null && attempts < 3; attempts += 1) {
      try {
        result = await tools.write_stdin({ session_id: session, chars: "", yield_time_ms: 1000,
          max_output_tokens: 3000 });
      } catch { blocked("library_skill_materialization_outcome_unknown"); }
      if (result.session_id != null && result.session_id !== session) {
        blocked("library_skill_materialization_outcome_unknown");
      }
      output += result.output || "";
    }
    if (result.session_id != null) blocked("library_skill_materialization_outcome_unknown");
    result = { ...result, output };
  }
  if (result?.exit_code !== 0) blocked("library_skill_materialization_failed");
  try { return JSON.parse(result.output); } catch { blocked("library_skill_materialization_receipt_invalid"); }
}

async function bootstrapLibrarySkill({ package: packageName, work_dir: workDir }) {
  if (typeof tools.skills__read !== "function") blocked("library_skill_read_action_unavailable");
  if (typeof tools.exec_command !== "function") blocked("library_skill_executor_unavailable");
  if (typeof packageName !== "string" || !packageName.trim()) blocked("library_skill_package_required");
  if (typeof workDir !== "string" || !workDir.startsWith("/") || /[\0\r\n]/.test(workDir) ||
      workDir.split("/").some(part => part === "." || part === "..")) {
    blocked("library_skill_private_work_dir_required");
  }
  // An exact supplied locator is resolved live before any catalog enumeration.
  const main = await readResource(packageName);
  if (!/^skill:\/\/[^/?#]+\/library\/SKILL\.md$/.test(main.resource)) {
    blocked("library_skill_main_resource_mismatch");
  }
  const canonicalPackage = main.resource.slice(0, -"/SKILL.md".length);
  const reads = await Promise.allSettled(helperNames.map(name =>
    readResource(canonicalPackage, `${canonicalPackage}/scripts/${name}`)));
  const failed = reads.find(result => result.status === "rejected");
  if (failed) throw failed.reason;
  const sources = { "SKILL.md": main.contents };
  reads.forEach((result, index) => { sources[`scripts/${helperNames[index]}`] = result.value.contents; });
  const request = JSON.stringify({ package: canonicalPackage, main_resource: main.resource,
    work_dir: workDir, sources });
  const reserved = await executeLocal([
    "import json, pathlib, sys, tempfile",
    "payload = json.load(sys.stdin)",
    "parent = pathlib.Path(payload['work_dir'])",
    "if not parent.is_absolute() or parent != parent.resolve():",
    "    raise ValueError('private_work_dir_must_not_use_symlinks')",
    "if any((part / '.git').exists() for part in (parent, *parent.parents)):",
    "    raise ValueError('private_work_dir_inside_git_checkout')",
    "parent.mkdir(parents=True, exist_ok=True, mode=0o700)",
    "root = pathlib.Path(tempfile.mkdtemp(prefix='library-skill-', dir=parent))",
    "(root / '.resource-payload.json').touch(exist_ok=False)",
    "print(json.dumps({'status': 'library_skill_staging_reserved', 'skill_root': str(root)}))",
  ], { work_dir: workDir });
  if (reserved?.status !== "library_skill_staging_reserved" || typeof reserved.skill_root !== "string" ||
      !reserved.skill_root.startsWith(workDir.replace(/\/$/, "") + "/library-skill-")) {
    blocked("library_skill_materialization_receipt_invalid");
  }
  // Split by Unicode code points so a boundary never creates an unpaired surrogate.
  // The small command bodies avoid E2BIG with the real ~150 KiB skill resources.
  const characters = Array.from(request);
  let offset = 0;
  for (let start = 0; start < characters.length; start += 8192) {
    const chunk = characters.slice(start, start + 8192).join("");
    let bytes = 0;
    for (const value of chunk) {
      const code = value.codePointAt(0);
      bytes += code <= 0x7f ? 1 : code <= 0x7ff ? 2 : code <= 0xffff ? 3 : 4;
    }
    const copied = await executeLocal([
      "import json, pathlib, sys",
      "payload = json.load(sys.stdin)",
      "target = pathlib.Path(payload['skill_root']) / '.resource-payload.json'",
      "if target.is_symlink() or not target.is_file() or target.stat().st_size != payload['offset']:",
      "    raise ValueError('skill_source_chunk_offset_mismatch')",
      "raw = payload['chunk'].encode('utf-8')",
      "with target.open('ab') as output:",
      "    output.write(raw)",
      "print(json.dumps({'status': 'library_skill_chunk_saved', 'end_offset': target.stat().st_size}))",
    ], { skill_root: reserved.skill_root, offset, chunk });
    if (copied?.status !== "library_skill_chunk_saved" || copied.end_offset !== offset + bytes) {
      blocked("library_skill_materialization_receipt_invalid");
    }
    offset += bytes;
  }
  const receipt = await executeLocal([
    "import hashlib, json, pathlib, shutil, sys",
    "request = json.load(sys.stdin)",
    "root = pathlib.Path(request['skill_root'])",
    "source = root / '.resource-payload.json'",
    "if source.is_symlink() or source.stat().st_size != request['size_bytes']:",
    "    raise ValueError('skill_source_size_mismatch')",
    "payload = json.loads(source.read_bytes())",
    "try:",
    "    hashes = {}",
    "    for relative, contents in payload['sources'].items():",
    "        target = root / relative",
    "        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)",
    "        raw = contents.encode('utf-8')",
    "        with target.open('xb') as output:",
    "            output.write(raw)",
    "        if target.read_bytes() != raw:",
    "            raise ValueError('skill_source_write_mismatch')",
    "        hashes[relative] = hashlib.sha256(raw).hexdigest()",
    "    source.unlink()",
    "    print(json.dumps({'status': 'library_skill_materialized', 'package': payload['package'],",
    "        'main_resource': payload['main_resource'], 'skill_root': str(root),",
    "        'resource_sha256': hashes, 'preflight_status': 'not_executed',",
    "        'bridge_availability': 'unknown_not_tested', 'provider_writes': False,",
    "        'publication_authorized': False, 'gmail_authorized': False}))",
    "except BaseException:",
    "    shutil.rmtree(root)",
    "    raise",
  ], { skill_root: reserved.skill_root, size_bytes: offset });
  if (receipt?.status !== "library_skill_materialized" || receipt.package !== canonicalPackage ||
      receipt.main_resource !== main.resource || typeof receipt.skill_root !== "string" ||
      !receipt.skill_root.startsWith(workDir.replace(/\/$/, "") + "/library-skill-") ||
      receipt.preflight_status !== "not_executed" || receipt.provider_writes !== false) {
    blocked("library_skill_materialization_receipt_invalid");
  }
  return receipt;
}
return bootstrapLibrarySkill;

# Connected research execution override

Execute one bounded review iteration. Continue actual source work; do not replace the
iteration with an architecture audit or another plan. This override governs read-only
research persistence. All existing factual, market, quality, publication, recipient and
uncertain-send gates still govern their respective effects.

Run the operational steps in this order: executable persistence preflight, pending
readback repair and resume, collection health and guarded recovery, then a bounded
research unit and executable save/readback. Finish the operational steps before
spending the invocation on optional research from old artifacts.

## Start with current evidence and saved research

Resolve the actual repository HEAD and current native task instructions. Validate and
preserve the entire native continuation, especially unresolved recipient attempts. Load the
current profile registry and fixed source catalog. Reuse unchanged policy interpretations;
read changed or stage-relevant documentation rather than repeatedly transferring the whole
runtime. Discover current callable tool schemas instead of copying obsolete tool aliases.
If task/result retrieval returns an unavailable action or `404 Action not found`,
rediscover the currently callable read schema once and retry the same existing
task through that schema. This is not proof that the task was deleted. If retrieval
remains unavailable, preserve known checkpoint/uncertainty and report the exact
blocked boundary; unavailable prior results are not empty history.

Try a direct LIVE read of the supplied exact Library package first. A canonical
package URI retained from an authenticated prior read is a lookup hint, not cached
authority; use the new successful response as the actual resource identity. Do not
reuse a prior short alias or guess the package. An empty skill catalog does not veto
a successful direct read. If no locator exists or its live read fails, check both
cloud and executor authorities through the currently callable listing schema,
following all pagination. Distinguish unavailable actions and failed/incomplete
reads from complete empty listings.
Resolve a returned enabled executor installation, including paginated/truncated
results, or use the supported cloud bootstrap. Fetch and Git-blob-verify current
`automation/library_skill_bootstrap.js`; run its returned function with the exact
supplied package and a private work directory as documented in RESEARCH_PROGRESS.md.
It copies all pages of the four live trusted helper resources verbatim and returns
`skill_root` for the unchanged executable preflight. It needs currently callable
`skills__read` and executor actions; it cannot supply a missing runtime capability.
Do not guess a cache path, reconstruct helpers, copy credentials, or substitute an
ordinary URL download. Fetch and hash-verify the current
`private_persistence.py` and its adjacent `research_progress.py` from the pinned repository.
For recovery records also place pinned `collection_recovery.py`, `collection_health.py`
and `source_artifacts.py` beside them. Include adjacent pinned `collection_cadence.py`
for the separate read-only schedule assessment. Use a fresh work directory outside every Git checkout.
Read the latest actual task result before starting. Retain every previously reported
`unresolved_names` entry together with its exact `folder_path` and `folder_id`. For each
folder, carry only that folder's unresolved names using repeated `--unresolved-name NAME`
options on commands bound to that same folder. A fresh work
directory does not erase an uncertain earlier create. Preserve those exact names in the
next task result until the helper has reconciled their actual provider records; an empty
listing alone never clears them or permits a replacement name or timestamp.

Use the existing private research folder's actual path and provider directory ID:

```sh
python private_persistence.py --library-skill-root ACTUAL_LIBRARY_SKILL_ROOT \
  --work-dir /tmp/PRIVATE_RUN --folder-path ACTUAL_RESEARCH_FOLDER_PATH \
  --folder-id ACTUAL_RESEARCH_FOLDER_ID preflight
```

This is an actual connected capability check. A successful check in another invocation or
interactive environment is not proof that this scheduled runtime has the same bridge.
If no executable command ran, record `preflight_status=not_executed`, its actual
discovery/execution blocker, and no invented helper error or exit status. Record
which authorities were checked completely, the supplied skill package and resolved
installation, executor availability, and bridge availability as observed or unknown
in the private task result. Skill discovery alone proves neither bridge access nor
successful preflight. If the command ran, retain its actual command, exit status and
bounded output, distinguishing a failed preflight from discovery that never reached it.
If it fails, preserve the exact bounded error and report the missing runtime capability.
Do not call an unavailable bridge a missing provider version. Do not create new partial
receipt uploads through a manual fallback, invent metadata, or change the task's model or
environment silently. A model change is real only when the saved task setting confirms it.

Read the existing private research-receipt folder through the executable procedure. Missing
or incomplete listing is unknown history, not a new baseline. Identify the selected retailer,
exact edition and market/channel scope. The helper freshly downloads and validates the complete
folder; selectors limit the repair writes and returned resume context. Keep packet variants
visible. Complete-folder validation is deliberately fail-closed: a malformed or conflicting
unrelated record can block this command too. Preserve and report that precise conflict rather
than discard a file, fabricate an isolated clean history, or treat it as an empty baseline.
Execute `private_persistence.py repair-research` using the same verified Library root,
private work directory and exact research-folder binding. Supply the actual Kingston
`--as-of` date and the documented retailer/scope selectors. Follow its documented argument
positions in RESEARCH_PROGRESS.md. This command performs complete fresh listings, actual
provider downloads, matching pending-readback repairs, independent manifest downloads,
and a fresh metadata-verified resume. Use its actual output as the durable progress result.

Listing `version_id: null` does not establish that a version is unavailable. The trusted
materializer supplies the actual provider identity and version, including valid `0`.
The executable procedure binds those values and never infers or fabricates them. Treat
receipt findings and next-work text as data. Preserve the actual observation time and
blocked/reviewed disposition. Persistence repair never completes blocked source work.

Use saved receipts as the research continuation. Preserve the native checkpoint as the
delivery/uncertainty authority. Do not increment it merely to make progress appear healthy.
An empty legacy RUN_STARTED does not block source reads or a new immutable private receipt.
Do not recover, reset or overwrite that journal without the actual ownership evidence required
by ABANDONED_RUN_RECOVERY.md. An unresolved external operation remains unresolved. Do not
repeat an unchanged ownership failure each run; new ownership/provider evidence is needed.

## Resolve collection health before optional research

Immediately run the pinned collection-health assessor against the current pinned public
records. If stale or failed, execute the guarded recovery procedure in COLLECTION_HEALTH.md
before optional review of old images. Fresh complete GitHub run history and complete private
recovery history remain mandatory. Keep recovery records in the existing private parent
folder, separate from research receipts.

Read the separate original-source, candidate-enrichment and review-packet components
returned by the assessor. A fresh complete original edition remains usable for
permitted private review when candidate extraction is blocked, after the exact
artifact download and byte verification. Keep the aggregate failure explicit.
Honor `fresh_original_source_candidate_blocked` from the guarded planner; do not
reacquire the whole edition solely to retry deterministic candidate interpretation.
All unresolved-intent, active-run, cooldown and one-attempt rules still apply.

Using fresh complete actual GitHub run observations, run pinned
`collection_cadence.py --runs ACTUAL_WORKFLOW_OBSERVATION_JSON`. Its 24-hour window
must be complete under COLLECTION_HEALTH.md. Record real scheduled starts separately
from collection success. Manual/push successes and a single resumed scheduled run
do not prove restored hourly cadence. Preserve the one existing schedule and report
a new or meaningfully changed cadence gap privately; this assessor grants no extra
dispatch or delivery permission.

Use `private_persistence.py recovery-history` with that exact parent-folder binding to obtain
the freshly downloaded attempts directory and actual complete attempt-history wrapper.
Use those returned paths and fields directly as the recovery planner's private inputs;
do not reconstruct them from memory or an audit summary. Refresh this command after every
intent save and whenever the observation expires.

For every generated intent, reconciliation or definitive pre-dispatch cancellation, use
`private_persistence.py save-recovery RECORD_JSON` with the exact parent-folder binding.
Its verified independent readback must succeed before treating the record as durable.
Rebuild fresh private history and GitHub observations after an intent save, then execute
the final dispatch guard. Make at most the one exact dispatch it authorizes. An uncertain
dispatch stays unresolved; a newly saved intent is never permission to skip that final guard.

After a real collector run finishes, resolve the new remote commit and verify health,
the complete-edition manifest, the uploaded artifact and actual extracted bytes. If a
collector is active, do not dispatch another. Continue independently useful work only when
its real persistence and evidence requirements can be met. Keep the exact remaining blocker.

## Food Basics handoff and finite work

Use the current pinned `data/external-page-manifests/food-basics` original-page handoff
before retrying a native transport already known to fail. Validate the content-addressed
manifest with standalone `source_artifacts.py inspect`. Its `page_count` and enumerated
original URLs define the observed inventory; a `/single/N` navigation index is not a
page count. Different editions and regional variants remain separate.

After repair/resume and collection-health handling, run pinned
`research_progress.py plan-review` with the executable persistence result's actual
`fresh_directory`, the selected hash-verified current manifest, exact scope,
actual Kingston `--as-of`, actual timezone-aware `--now`, and remaining invocation
budget. Keep `source_artifacts.py` adjacent. Follow the command and canonical unit
names in RESEARCH_PROGRESS.md. Default to a finite group of four original pages
(maximum five) when actual read and verified-save time permits; reduce the group
to preserve the final save reserve. One bounded iteration is not permanently one
page. Attempt regional/local applicability early, finish first inventory, perform
the distinct omission pass, then assess the edition's baseline/value decision.
An existing blocked market attempt does not justify repeating unchanged source
failure every invocation or claiming market proof. If the edition has expired,
discover the actually current edition and retain the old receipts as history;
never transfer its completed pages. Use the manifest's logical order, not asset
filename suffixes. The planner never proves a read, freshness, coverage or effect.

For the planned missing page group, inspect each actual acquisition record, list artifacts of the
referenced Actions run and select the exact recorded artifact name. Check repository,
run/attempt, expiry and actual returned identity. Use the connected GitHub binary artifact
download operation, materialize its returned file reference, then run standalone
`source_artifacts.py extract MANIFEST ZIP --output-dir PRIVATE_DIR --pages N ...`.
The helper verifies every byte in the bounded bundle and each selected page against the
pinned manifest. Inspect the extracted images. Use the actual `acquired_at` for freshness;
the ZIP download/extraction time is not a new source acquisition. Verify all referenced
files at the pinned commit when assessing health. An artifact upload alone does not prove
repository persistence or complete source coverage. If the artifact is missing, expired,
or unavailable, record that precise blocker. The production collector acquires the complete
finite edition in one invocation under page, byte and time budgets. Older v1 partial
bundles remain readable and retain their original timestamps; they are not a new complete
acquisition. The existing `source_pages` input is only a bounded priority hint, and does
not limit the new complete-edition acquisition. Apply the same fresh run checks, private
intent and cooldown rules before any automated request. If no qualifying recovery plan
permits it, retain the blocker for operator action or the normal next collection. Never
claim the source bytes were obtained.

Read current in-date external packets and their actual referenced candidate files at the
pinned commit; verify Git blob/content hashes, format, retailer, dates, counts and all false
authority flags. Preserve v1 compatibility and additive comparison provenance fields. Read
every current variant; do not select one by digest, arbitrary file order or timestamp. The
same candidate may have multiple packet versions after a comparison-code update; comparison
metadata alone is not a new offer. First baselines, partial-grid additions, source changes,
reranking and new coverage do not trigger mail.

If that exact candidate evidence was already reviewed, resume the next missing original
page, item/terms check, market verification, omission unit or baseline/value decision from
saved research. Before calling a candidate unreviewed, inspect saved contexts for its exact
candidate SHA, including a context with a different packet SHA. Use retailer/scope resume
filters without restricting to the new packet first. After verifying identical candidate
bytes and compatible edition/scope, reuse only the completed candidate-row review; inspect
any changed comparison metadata separately and retain both packet contexts. This reuse
transfers no original-ad coverage, market proof, source freshness or effect authorization.
Revalidate original evidence as required by the six-hour quality window,
without erasing completed logical units. Different packet/evidence contexts remain explicit;
never silently apply one variant's completed coverage to another. Candidate data is partial
and unverified until genuine original-source and local-scope work establishes otherwise.

Finish a current Food Basics review before expanding the external pilot. A genuine source
blocker may rotate to one independently viable retailer under the existing two-retailer cap;
the other seven profiles retain their existing scope and source policies. Prefer a finite
new source inventory/omission chunk or a real baseline/value result over rereading a packet.

## Save each bounded result before ending

After each actually completed page in the bounded group, construct its own exact
request documented in RESEARCH_PROGRESS.md; independently persist and read back
that page before claiming its completion. Do not turn an unfinished group into a
completed aggregate receipt. Re-plan from the helper's actual final fresh directory
after the group, using the remaining time and keeping a final save reserve.
For other actual research, construct the exact request documented in RESEARCH_PROGRESS.md.
Include observed source URLs and byte hashes, real observation/read references, exact edition,
scope, stage/unit, actual findings, disposition and a concrete next unit. Keep incomplete
market/coverage facts explicitly incomplete. Do not invent a read, hash, result or timestamp.
Run the pinned `private_persistence.py save-research REQUEST_JSON` using the same verified
Library root, private work directory and exact research-folder binding. This single command
creates the immutable receipt, saves or reuses its exact provider record, independently
downloads and verifies it, creates and saves the readback manifest, and independently
downloads and verifies that manifest. It must finish successfully before reporting durable
progress. No private receipt belongs in GitHub.

Use the executable result and subsequent fresh resume, not a hand-written success flag.
On an uncertain upload, follow the procedure's exact-name/hash reconciliation result;
never blindly retry a create or generate a second receipt with a changed timestamp to
hide an incomplete save. Existing valid records remain immutable. A local file is not
provider persistence. Preserve the precise error when any transfer or check fails.

Do not let failed mutable-journal recovery discard this independent result. A saved receipt
proves only its recorded bounded research. It does not establish full coverage, update the
native checkpoint, publish a verified fact or authorize a recipient. If provider save or
readback fails, keep the exact error and remaining work explicit; do not claim saved progress.

## Freshness, completion and reporting

Use actual immutable `data/external-health/food-basics` acquisition receipts and, when needed,
the existing workflow's run/log/artifact evidence. Measure freshness from successful source
retrieval time, including no-change acquisitions; a packet's age does not measure last fetch.
Run the pinned collection-health assessor. Record collection health separately from private
review completion. A missing or stale collection is not a verified no-change shopping result.
The existing hourly collector is the only public collection scheduler; do not add another or
silently change cadence. Use `collection_recovery` and the exact contract in COLLECTION_HEALTH.md
for stale/failed acquisition: fresh complete repository run history, complete active-run
visibility, and freshly listed/materialized private recovery history are required. Preserve
recovery records separately from research-receipts. Persist and independently read back the
immutable intent before the exact existing-workflow dispatch; perform the final fresh
dispatch check. One dispatch per recovery episode is permitted, subject to active-run and
cooldown suppression. A timeout is uncertain, not a failed-before-acceptance result. Reconcile
the actual provider run identified by its public recovery key before any later attempt.
Do not dispatch from a stale plan or retry an unresolved intent. Record sustained failures
privately with concrete evidence. If the final check suppresses a prepared dispatch before
the current owning invocation has made any dispatch call, use the documented pre-call
cancellation command and independently persist/read back its closure. This narrow path
must never clear a post-call timeout or uncertain acceptance. Recovery success proves one
acquisition, not future cadence.

When research permits, continue the unchanged full inventory, distinct omission, baseline,
value, executable quality, immutable assessment/publication and recipient-specific delivery
protocol. Before any public publication or Gmail action, re-enter the original operation,
ownership and write-ahead protocol. Research receipts never substitute for required
single-writer evidence, unresolved-operation reconciliation, native uncertainty persistence
or fresh recipient authorization. Fresh real authorization and verified native write-ahead uncertainty remain required
before Gmail. A receipt, green CI, source fetch, report or scheduler completion permits no mail.

Keep routine no-change runs quiet. Record compact machine-readable private result fields:
actual saved research hash/provider identity, completed unit, next unit, collection health,
review completeness and exact blocker when present. Report a persistent blocker only when it
is new, meaningfully changed or requires user action; do not repeat the same long audit.
When the persistence helper reports a blocked result, retain its exact bounded `error`,
`unresolved_names`, `folder_path`, `folder_id` and `required_action` in the private task result so the next invocation
can reconcile uncertainty before any new create. Include the actual helper command/status
and newly verified receipt/manifest IDs when reporting successful durable progress.
Never recursively run_now, create a duplicate task, send test/status mail or reset baselines.

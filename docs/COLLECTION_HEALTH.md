# Collection freshness and failure evidence

The existing Food Basics workflow remains the only scheduled public collector.
Its hourly cron is a requested cadence, not proof that a successful retrieval
occurred. Inspect the last actual acquisition, including no-change acquisitions.
An old content-addressed candidate filename is not a stale-fetch signal.

## Acquisition receipt

The workflow runs the fixed collector through this standard-library wrapper:

```sh
PYTHONPATH=src python -m grocery_flyer_watch.collection_health collect --output /tmp/food-basics-acquisition-health.json
```

The wrapper takes the public GitHub run ID, attempt, event, and checked-out
commit from `GITHUB_RUN_ID`, `GITHUB_RUN_ATTEMPT`, `GITHUB_EVENT_NAME`, and
`GITHUB_SHA`. Explicit corresponding arguments are supported for an identified
GitHub run. Do not invent an Actions identity for an interactive source read.
The wrapper calls the fixed production collector once, with a six-minute limit.
It records real acquisition start/end timestamps, the process exit status and
bounded failure codes. Before recording success it checks the ordered collector
events and actual source/candidate/review files, SHA-256 filenames, edition,
candidate reference, row count, and false authorization flags. A zero exit alone
is insufficient. A nonzero exit or missing proof always remains failure.

The production workflow also supplies `--require-source-artifacts`. That flag
requires the real Actions acquisition context and a complete original-page
handoff in the source record. The wrapper validates every enumerated page and
binds its acquisition time, run and attempt to the actual collector invocation.
It also binds the edition, archive URL, page-1 URL and original page-1 hash to
the source record. Partial acquisitions and replayed older bundles cannot become
a new successful full-edition receipt. Historical v1 records and artifacts remain
readable. A manifest is
metadata, not proof that its Actions artifact uploaded successfully or remains
available; the reviewer must download and verify the actual image bundle.

Each attempt produces a public, immutable `external-collection-health-v1` file:

`data/external-health/food-basics/<UTC-finish-date>/<sha256>.json`

- `success_changed`: acquisition succeeded and at least one source, candidate,
  or review record was newly created. This does not establish a price change.
- `success_no_change`: acquisition succeeded and all those records were reused.
  This still creates a new health receipt with the actual retrieval time.
- `failed`: the collector failed or its success proof could not be verified.
  Successfully obtained source evidence can be retained without claiming the
  whole acquisition succeeded.

The source/candidate/review paths point to immutable records. Neither those
records nor the health file claim full coverage, verified local applicability,
review quality, publication permission, or mail authorization. No private
reviewer state, shopping preferences, recipients, or delivery data belongs here.

The receipt says `repository_persistence=not_confirmed_by_acquisition`. The
subsequent workflow step stages only the allowed create-only public data paths
and attempts a normal push. Independently inspect that step or read the exact
file from a real remote commit before claiming persistence. The same public
receipt is uploaded as an Actions artifact even if the push fails; **an artifact
does not mean main was updated**. The workflow retains a failure outcome when
acquisition or publication of its collected records fails. No forced push or
new scheduler is introduced.

## Read-only assessment

```sh
PYTHONPATH=src python -m grocery_flyer_watch.collection_health assess --root .
```

The default stale threshold is two hours, a health-reporting threshold allowing
one delayed hourly check. `--max-age-seconds` can select another explicit
threshold; `--now <UTC timestamp ending Z>` supports a reproducible assessment.
The command verifies receipt hashes, schema, run identity uniqueness, timestamp
ordering, and the latest successful acquisition's referenced records. It rejects
timestamps more than five minutes in the future and conflicting receipts for
one Actions run/attempt. It never silently treats a malformed proof as healthy.

The output reports `fresh`, `stale`, or `missing` based on the last successful
acquisition. It separately reports the latest attempt's outcome and failure.
Thus a recent failure after an earlier fresh success is visible and
`collection_healthy` is false. If there are no new-format receipts, freshness is
missing/unknown; older Actions acquisition logs may be inspected separately.
Never reconstruct historical health receipts or mark old candidate timestamps
as successful retrieval times.

The assessor checks local bytes. When used by the connected reviewer, acquire
those exact files from the pinned remote commit first; an uncommitted local
receipt is not remote persistence. Its output deliberately leaves
`repository_persistence=not_verified_by_this_command` and
`reviewer_progress=not_assessed`. Private research receipts and native checkpoint
advancement must be inspected independently. A healthy collector is not proof
that the shopping review completed or an alert was sent.

## Independent component health

The immutable acquisition receipt remains `external-collection-health-v1`.
Historical receipts and their timestamps are not rewritten. The read-only
assessment adds `components.original_source`, `candidate_enrichment`, and
`review_packet`, while preserving the aggregate failure and freshness fields.

`original_source` independently verifies retained source records even when a
later candidate stage failed. It accepts complete v2/v3 manifests, binds the
run/attempt and acquisition interval, and measures age from the **oldest actual
page retrieval** in that edition. It reports the edition as current, expired or
future using America/Toronto. Partial v1 bundles never become complete by assertion.
`artifact_verification=independent_download_required` remains explicit: valid
metadata does not prove that the remote artifact is available or has been read.

Candidate availability and packet availability refer to the latest attempt.
If a generic featured grid has moved to another week, the original source can
remain usable for private research while the candidate stage stays blocked.
The source record can retain a bounded `candidate_source_observation`: a fixed
public source URL, actual response/heading hashes, observation time, requested
edition and parsed date claims. It contains no raw heading, arbitrary response
body, private diagnostics, review state or delivery metadata. A source observation
is retail evidence, not a completed review or an authorization.

`candidate_only_failure=true` is deliberately narrow: the latest failed attempt
must contain a verified, fresh, current, complete original edition and a recognized
candidate-content failure. This does not make aggregate collection healthy.
The recovery planner suppresses an unnecessary full image reacquisition for that
case, returning `fresh_original_source_candidate_blocked`. Existing unresolved
intents, active-run checks, cooldowns and used-episode limits still take precedence.
If this suppression occurs during the owning invocation's final guard before any
dispatch call, the existing independently saved pre-call cancellation path can
close its prepared intent. It cannot close an uncertain post-call attempt.

## Verify actual hourly execution

The existing workflow requests one collection at minute 43 of every hour UTC
(`43 * * * *`). GitHub's scheduled run history provides evidence of actual starts.
Pushes that change collector code on `main` also exercise the acquisition path.
Schedule, test and documentation changes run the offline CI checks, keeping those
changes from initiating a live acquisition.

Run the pinned read-only cadence assessor with the same fresh actual GitHub
observation used for recovery:

```sh
python collection_cadence.py --runs /private/actual-workflow-observation.json
```

Keep `collection_health.py` and `collection_recovery.py` adjacent when executing
standalone. Fetch all repository run-history pages, or enough unfiltered history
to cover the 24-hour cadence window plus complete active-status visibility under
the recovery contract. An incomplete window, stale observation, wrong repository,
duplicate runs or hidden active-run history fails closed.

Only actual `event=schedule` runs on the main branch count. Manual dispatches,
pushes and unrelated CI cannot clear a missing schedule. The result separates
recent schedule starts from successful scheduled outcomes and from independently
verified acquisition health. The 24-hour window expects 24 scheduled starts and
requires at least 23, allowing one delayed or missing start. A two-hour maximum
observed gap also applies; larger gaps remain visible in the window. A sustained
90-minute or two-hour schedule fails the hourly density requirement even when
no individual gap exceeds two hours.

Three recent starts are needed before `recent_schedule_starts_consistent` becomes
true. Their two intervals must each be at least 30 minutes and at most two hours,
and their average must be at most 75 minutes. This permits an isolated delayed
start that catches up, such as intervals of 90 and 30 minutes, while rejecting a
sustained slower cadence. A single resumed run or a burst of delayed starts
cannot prove restored cadence. The result reports the expected and minimum
window counts, actual recent intervals, and their average so the decision can be
reviewed independently.

Keep cadence results in private operational task results. The helper never
dispatches or alters schedules. A known gap requires inspection of the existing
workflow/provider state and later real scheduled-run evidence; another manual
success cannot close it. The native hourly task can perform this check without
creating an additional monitor, recipient, delivery channel or scheduler.

## Bounded stale-collection recovery

`collection_recovery.py` is a standard-library decision helper for the **existing**
collector. It does not dispatch a workflow, create a scheduler, change the hourly
cron, update private task state, send mail or authorize publication. The native
reviewer performs one actual connector dispatch only after the steps below.

The helper re-executes `collection_health.assess` against the actual pinned
repository bytes. It requires a fresh, complete observation of recent collector
runs and all potentially active runs, plus freshly materialized private recovery
history. Missing, corrupt, truncated or stale evidence blocks recovery rather than
being treated as an empty history. Its observations expire after five minutes.

The decision rules are:

- A healthy collection needs no catch-up.
- Any collector run in `queued`, `in_progress`, `waiting`, `pending` or `requested`
  suppresses dispatch. This includes an older waiting run or one on another branch
  of the same workflow because the workflow shares one concurrency group.
- Any actual collector `workflow_dispatch` created within two hours suppresses
  another dispatch, even if it failed. Unrelated CI runs do not count.
- Before dispatch, create and independently read back one immutable **private**
  intent. Its recovery key derives only from the public repository/workflow and
  last successful acquisition time; it contains no recipient or private identity.
- A missing response or timeout leaves that intent unresolved. An empty GitHub
  run list is never permission to retry. Only an actual matching provider run,
  named `Food Basics recovery <key>`, resolves the attempted dispatch.
- A strictly later independently validated successful acquisition receipt, bound
  to the matching successful main-branch **scheduled** provider run and exact
  source commit and acquisition interval, can establish a distinct recovery
  episode. The old intent is retained as historical unresolved evidence, never
  cancelled or retried. Without that later positive evidence, it remains a
  blocking uncertainty. Active-run, cooldown, used-key and final fresh checks
  still apply. This is not proof of repaired hourly scheduling.
- At most one catch-up is attempted for a given last-successful-acquisition
  episode. A failed catch-up without a newer successful acquisition requires a
  private operational escalation, not another automatic attempt every hour.
- A later successful acquisition permits a new recovery episode if collection
  subsequently becomes unhealthy. Recovered freshness is not proof that future
  cron invocations will occur; observe subsequent acquisitions separately.

### Actual workflow observation

Use the available connected GitHub GET for:

`https://api.github.com/repos/MikuMikuMe/grocery-flyer-watcher/actions/runs?per_page=100&page=1`

The repository-wide endpoint is supported by the native GitHub connector. Keep
the complete returned JSON response, including `total_count` and every
`workflow_runs` entry, unchanged in a private wrapper:

```json
{
  "format": "github-collection-runs-observation-v1",
  "observed_at": "ACTUAL_UTC_READ_TIME_ENDING_Z",
  "requests": [
    {
      "url": "ACTUAL_REQUEST_URL",
      "response": "REPLACE_WITH_THE_ACTUAL_RESPONSE_OBJECT"
    }
  ]
}
```

The strings above are illustrative placeholders, not evidence. The helper checks
the canonical repository ID and exact `.github/workflows/external-collection.yml`
path before making collector decisions. Do not filter the response manually or
substitute a CI run. The workflow-specific API endpoint is also accepted when a
connector actually supports it.

When `total_count` exceeds the returned rows, either fetch every page, or keep
enough unfiltered first pages to cover the complete two-hour cooldown and also
fetch complete status-filtered responses for **each** of `queued`, `in_progress`,
`waiting`, `pending`, and `requested`. Use the same endpoint with
`?per_page=100&status=STATUS&page=1` and paginate each response if necessary.
Append those actual request/response pairs to `requests`. A recent first page by
itself cannot exclude an older queued run. Inconsistent pagination or concurrent
changes that produce conflicting run snapshots require a fresh observation.

### Private attempt history

Use the existing private runtime parent folder, **not** the research-receipts
subfolder or a Git checkout. Freshly list it with full pagination and materialize
every file ending `.collection-recovery.json` using the supported Library
downloader. This includes intents, provider-run reconciliations and definitive
pre-dispatch cancellations. An empty history must come from a real, complete,
fresh listing.

The executable `private_persistence.py recovery-history` procedure performs this
sequence using the current installed Library skill and the exact parent-folder
path and ID. Use its returned attempts directory and attempt-history wrapper
directly. For intents, reconciliations and cancellations, use its `save-recovery`
command to save once and independently verify the provider record. See
RESEARCH_PROGRESS.md for common arguments, capability preflight and uncertain
create handling. Saving a recovery record never authorizes dispatch; the final
fresh guard below remains mandatory.

Create this wrapper from that actual listing and downloaded identity metadata:

```json
{
  "format": "private-collection-recovery-history-v1",
  "observed_at": "ACTUAL_UTC_LIST_TIME_ENDING_Z",
  "directory_id": "ACTUAL_EXISTING_PARENT_DIRECTORY_ID",
  "listing_complete": true,
  "evidence_ref": "ACTUAL_LISTING_REFERENCE_OR_RETAINED_RAW_RESULT_HASH",
  "files": [
    {
      "name": "ACTUAL_SHA256.collection-recovery.json",
      "library_file_id": "ACTUAL_PROVIDER_FILE_ID",
      "library_version_id": "ACTUAL_PROVIDER_VERSION"
    }
  ]
}
```

For a genuinely empty complete listing, `files` is `[]`; do not create this
wrapper from memory. The helper checks the exact downloaded provider ID and
version xattrs, canonical bytes, content-addressed filename, target workflow and
false authority flags. A listing version of `null` may be resolved only by the
actual `user.library-file-version` metadata attached by the trusted downloader.
Real version `0` is valid; missing evidence is never converted to zero.

These offline checks cannot prove that the caller contacted a provider. Actual
connector listing, upload and independent download evidence remain required.
Never attach invented xattrs to an operational record to satisfy a check.

### Plan, persist, recheck and dispatch once

Use pinned `collection_recovery.py`, `collection_health.py` and
`source_artifacts.py` together. Module execution and direct standalone execution
are supported. The following paths are private examples:

```sh
python collection_recovery.py --root /private/pinned-public-repository \
  --runs /private/actual-workflow-observation.json \
  --attempts-dir /private/fresh-recovery-downloads \
  --attempt-history /private/actual-recovery-history.json \
  --write-records /private/new-recovery-records
```

Only `action=persist_intent_then_dispatch_once` proposes a new catch-up. Its
`dispatch` object contains the exact arguments for the connected existing-workflow
dispatcher: owner, repo, workflow filename, `ref=main` and `inputs.recovery_key`.
`--write-records` creates local files with mode `0600`; `durable_saved` stays
`false`. These local writes do not satisfy the provider persistence step.

Upload the generated intent create-only to the existing private parent folder.
If an upload result is uncertain, find the exact content hash once rather than
creating another intent. Independently download the exact returned provider file
ID, resolve its actual version, and compare the entire bytes. Freshly rebuild the
complete attempt history and workflow observation **after** the intent save.
Then, in the same invocation and before the first connector dispatch, run:

```sh
python collection_recovery.py --root /private/pinned-public-repository \
  --runs /private/fresh-post-intent-workflows.json \
  --attempts-dir /private/fresh-recovery-downloads \
  --attempt-history /private/fresh-post-intent-history.json \
  --first-dispatch-intent ACTUAL_INTENT_CONTENT_SHA256
```

Only `action=dispatch_once` permits proceeding with that one already-authorized
collection call. This final check rejects an intent older than five minutes,
requires post-intent provider observations and rechecks active runs, cooldown and
the acquisition identity. If an active run appears, health changes or the intent
expires, do not dispatch from the old plan.

When the **owning invocation has made no dispatch call at all**, a suppressed
first dispatch can be closed without leaving a permanent unresolved intent:

```sh
python collection_recovery.py --root /private/pinned-public-repository \
  --runs /private/fresh-post-intent-workflows.json \
  --attempts-dir /private/fresh-recovery-downloads \
  --attempt-history /private/fresh-post-intent-history.json \
  --cancel-before-dispatch-intent ACTUAL_INTENT_CONTENT_SHA256 \
  --confirm-no-dispatch-call --write-records /private/new-recovery-records
```

This re-executes the final guard and only emits a cancellation for its actual
pre-call suppression or expiry. Save and independently read back the immutable
not-dispatched record before treating the intent as closed. It retains the
original intent hash, guard digest, reason and time. It does not consume the
episode's catch-up allowance, because no dispatch occurred. An assertion that no
call occurred must be truthful and belongs only to the owning invocation;
the offline helper cannot prove that the caller refrained from an external tool.

**Never use cancellation or `--first-dispatch-intent` after a connector call was
made, timed out, lost its response or has an uncertain outcome.** On later
invocations, use ordinary planning and provider reconciliation. An unmatched
intent then remains blocked. This blocks catch-up only; independent read-only
research can continue under its existing rules. The helper has no provider
credentials and cannot sandbox external tool calls; same-invocation one-call
discipline remains the native executor's responsibility.

After the one actual dispatch, freshly inspect GitHub. The matching real run
must have the recovery key in its exact display title, the expected workflow,
repository and main branch, and a creation time consistent with the intent.
Ordinary planning emits `new_reconciliations`; persist and independently read
back these immutable private records too. They bind the observed run to its
intent so older resolved attempts remain known after they leave recent run lists.
Run existence resolves dispatch acceptance only; actual acquisition health,
artifact availability, repository persistence and review completion remain
separate checks. None of these steps authorize an email.

## Validation

`tests/test_collection_health.py` uses synthetic records and injected offline
process runners. It tests fresh no-change acquisitions, failures, partial
retrievals, bad proofs, timestamp skew, immutable conflicts, and privacy schema.
It never contacts a retailer or sends mail. A live workflow run is still needed
to establish current source access, actual remote persistence, and the observed
schedule cadence.

`tests/test_collection_recovery.py` covers active and hidden waiting runs,
repository-wide CI filtering, incomplete pagination, cooldown after failed manual
attempts, actual zero-version metadata, uncertain dispatch, immutable intent and
provider-run reconciliation, one-attempt-per-acquisition behavior, and the final
fresh dispatch check. It also verifies that definitive pre-call cancellation
does not block future recovery and cannot replace uncertain post-call handling.
The tests never dispatch a real workflow. Live validation must use actual provider
observations and must not manufacture stale health to force a recovery when the
collector is already healthy.

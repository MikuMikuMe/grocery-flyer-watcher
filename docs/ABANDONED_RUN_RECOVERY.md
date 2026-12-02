# Executable startup and abandoned-run recovery

## Scope: shared-state recovery only

This procedure is required only before the corresponding shared journal mutation. It is
not the startup procedure for read-only research. Follow `RESEARCH_PROGRESS.md` to resume
or save immutable private research receipts without changing an abandoned journal. Missing
`verified_no_other_writer` remains a real blocker for recovery; never default it to true.
Do not retry the same inaccessible historical invocation or unchanged recovery rejection
on every run. A later terminal invocation may provide supersession evidence, but does not
by itself prove exclusive ownership. Preserve unresolved operations and delivery uncertainty.

Use the pinned offline `runtime_controller.py` command `recover` to generate a single local bundle for startup or recovery. This is not a scheduler or a delivery authorizer. Follow the existing native continuation, evidence, quality, publication and recipient safeguards.

The private request contains `action` (`start`, `recover_abandoned`, or `recover_start`), `expected_revision`, `checkpoint_sequence`, `verified_checkpoint`, `verified_no_other_writer`, and (for recovery) `verified_no_unresolved_delivery` and `latest_run` (actual native `id`, `recorded_status`, `scheduled_for`, `completed_at`, and `started_at` when available). For a new run include its unique `run_key`, actual `native_run_id` and `scheduled_for` if known, and actual UTC `observed_started_at` when either is unknown. Never substitute the previous invocation ID for the current one. Verify checkpoint schema, all native recipient uncertainty and single-writer evidence before making attestations. If they are unknown, stop unsafe recovery. Do not use recovery for PENDING, IN_PROGRESS, RESULT_SAVED or COMMITTED states; follow existing operation-specific reconciliation. A strictly later completed native record establishes supersession for an empty old run only with verified checkpoint and no other active writer; the old historical outcome remains unknown. When native identity/schedule was not exposed, require a later native start timestamp than the recorded local observation. Preserve exact prior outcome when known separately in history; do not infer success from scheduler completion.

```sh
python runtime-controller.py recover operation-journal.md --request event.json --history run-history.md --output next-operation.md --history-output next-history.md --handoff-output next-handoff.md
```

`recover_abandoned` closes the empty run without starting a fake invocation; `recover_start` also initializes the real current run; `start` initializes from IDLE or RUN_FINISHED. All outputs are separate new local files. Check exact current Library versions and native state before any writes. Upload history and handoff first (one batch), materialize both returned versions and compare exact bytes; then overwrite operation journal and materialize/compare its exact bytes. Treat the journal as the commit marker. Stable history keys and stable recovery body allow retry if interrupted before the final write. A START entry alone is not proof a run reached its WAL commit; reconcile orphan STARTs from actual native evidence. Never treat this as atomic multi-file storage or claim a journal upload succeeded from local output. No checkpoint increment or retailer completion during this path. After verified RUN_STARTED, continue actual planner/source work rather than return a startup report.

## Bounded maintenance recovery

Use this procedure only for intentional, authorized maintenance of the existing task,
never as a startup routine on each scheduled execution. It introduces no new scheduler
or lock service and does not weaken ownership, delivery or recovery requirements.

1. Preserve the task's current prompt, checkpoint, schedule, timing settings and enabled
   state. Pause future starts of this same task, then independently verify the paused
   state and unchanged schedule. **Paused alone does not prove quiescence:** drain any
   in-flight invocation and obtain actual terminal status and completion evidence. If
   another invocation raced with the pause, wait for it to become terminal too.
2. Establish one private-state maintenance writer. Other interactive/delegated workers
   must remain read-only, and the existing public collector must not write private state.
   Record the actual exclusion checks privately. A terminal run or unchanged file alone
   is not single-writer evidence. Unknown ownership still blocks mutation.
3. Freshly read and validate the complete native checkpoint and exact journal, history
   and handoff versions. Require unchanged matching checkpoint sequence, no unresolved
   delivery uncertainty, and an empty `RUN_STARTED` with no operation or result. Other
   journal states require their existing operation-specific reconciliation.
4. Generate a `recover_abandoned` bundle using the actual revision/sequence, genuine
   terminal invocation evidence, and attestations supported by the completed checks.
   Do not use `recover_start` to invent a maintenance or scheduled run. Preserve unknown
   historical outcome, the native checkpoint and all retailer/delivery completion state.
5. Recheck task quiescence and the exact source file versions immediately before saving.
   Use the provider's expected-version/CAS precondition when available; any mismatch
   requires rereading and regenerating from current evidence. If no atomic precondition
   is available, retain the verified sole-writer maintenance window and explicit version
   checks; do not describe those checks as CAS or a cross-file transaction. Save history
   and handoff first, independently download their exact saved versions, and compare both
   byte-for-byte. Save the operation journal last and independently read back its exact
   bytes. A partial or uncertain save must be reconciled before claiming completion.
6. Inspect the saved journal for `RUN_FINISHED`, no operation/result and unchanged
   checkpoint sequence. Reread the native checkpoint and verify it remains unchanged.
   Only after all saves/readbacks succeed and maintenance writes are finished, restore
   the task's original enabled state and verify its original schedule/timing settings
   and repaired prompt. Retain any unresolved error explicitly; never claim restoration
   or successful recovery without the corresponding provider evidence.

Keep actual invocation identifiers, timestamps, recipient state, provider versions and
maintenance evidence private. This procedure closes an empty abandoned invocation only;
it is not research progress, publication, or authorization to send mail.

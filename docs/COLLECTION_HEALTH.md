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

## Validation

`tests/test_collection_health.py` uses synthetic records and injected offline
process runners. It tests fresh no-change acquisitions, failures, partial
retrievals, bad proofs, timestamp skew, immutable conflicts, and privacy schema.
It never contacts a retailer or sends mail. A live workflow run is still needed
to establish current source access, actual remote persistence, and the observed
schedule cadence.

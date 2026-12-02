# External deterministic collection — Food Basics pilot

GitHub Actions handles bounded public acquisition, source hashing, candidate extraction,
immutable persistence and retries. This workflow runs hourly at minute 23 UTC and on manual
request or collector changes. It has no Gmail, private checkpoint, user preferences, receipt,
secret or personal address data. Native ChatGPT remains the sole evaluation and authorized
mail executor. The external workflow is collection only; no competing sender.

The pilot discovers a current dated weekly archive at SmartCanucks, fetches the actual first
JPEG and records its SHA-256, and requests the publicly accessible syndicated flyer index and
one matching Food Basics edition for the public Kingston store region K7L (not a personal
postal address). The endpoint is an unofficial web endpoint and may fail; do not bypass access
controls or assume service stability. Exact date/merchant match required, ambiguous editions
fail closed. Archive dates are metadata, not proof of a printed date or exact market variant.
If the syndicated endpoint fails, try the fixed WeeklyFlyer featured grid once; require the
visible date range to match the archive and accept only isolated explicit price strings.
This is partial and regional scope is unverified; exclude ambiguous multi-price blocks.
Candidate fields are source-provided numeric price and associated product/terms text, never
interpreted as unconditional cash prices, verified packs, or complete coverage. All candidates
are explicitly non-authorizing and require independent original ad verification. Do not turn
SAVE amounts, multi-buy or member prices into unconditional prices. A first-page fingerprint
alone is not full page inventory or an independent omission pass.

Source evidence and candidates use separate content-addressed create-only files:
`data/external-source-evidence/food-basics/<start>_<end>/<sha256>.json` and
`data/external-candidates/food-basics/<start>_<end>/<sha256>.json`. If syndicated extraction
fails after the original page fetch, retain the source evidence and mark the job incomplete.
Empty/failed retrieval never resets historical data. The same bytes or identical extracted fields and page hash (even if volatile HTML hashes change) reuse the same file;
conflicts fail rather than overwrite. No force pushes. Retry on a later hour if main moves.
The GitHub Actions logs provide actual collection outcomes. A passing synthetic fixture test
is not proof of live source access. Check actual commit and file before claiming a live batch.

The immutable `data/external-review/food-basics/<start>_<end>/<sha256>.json`
packet references the candidate file and reports conservative comparison against a single
prior edition with matching source, market, scope and channel provenance. Multiple immutable
snapshots of that exact edition are reconciled by exact name, description, brand and explicit
unit. A product observed at competing prices, even within one snapshot, is quarantined; other
unambiguous products remain comparable. Missing/conditional prices, missing package sizes and
item dates outside their edition remain excluded. Different source scopes or edition ranges
are never fused. A missing product in a partial snapshot does not mean it expired or disappeared.

Packets retain the v1 format and existing fields. `prior_candidate_paths` lists all selected
prior snapshots; each candidate price change also names its supporting paths.
`prior_candidate_conflicts` preserves competing prices and their source paths. The legacy
`prior_candidate_path` remains populated for one snapshot and is null for several; no hash or
latest-observation guess chooses a winner. Existing immutable packets are never overwritten.
A first baseline produces no price-drop claims. These are candidate comparisons, not verified
savings, complete coverage or notification eligibility; all authority flags remain false.

## Handoff and migration gates

1. Read the latest in-date immutable candidate and source evidence from actual GitHub HEAD.
2. ChatGPT reviews original source pages, exact region, printed prices, pack, terms and expiry;
   use the existing advertised_facts validator to promote only independently supported facts.
3. Apply existing historical price comparison, quality/build, independent omission and
   publication gates. All public assessed outputs remain separate; no alert on first baseline
   or source migration. Private recipient-specific history and authorization remain untouched.
4. Expand adapters one retailer at a time after real live tests. Staples and Costco require
   distinct collection/warehouse channels. This pilot does not claim the remaining seven are
   migrated, full inventory extracted, historical value computed or end-to-end delivery proven.
   Use the existing native task until the collector's live handoff is verified. No source or
   native state reset. No Vercel or paid API introduced.

## Executable original-page handoff

The Actions workflow requires the original-page handoff explicitly. It follows the
archive's **observed** `/all` link, verifies the same weekly dates, and derives the
logical inventory from its actual original JPEG URLs. The URLs must form one source
family with contiguous logical page numbers. Navigation positions such as
`/single/18` are zero-based positions, not a flyer page count. A discovered 19-page
inventory therefore includes logical page 19. Page count is never hard-coded.

Each run reacquires the already-required first page plus at most four additional
original pages. Additional pages are selected in this order: explicitly requested
pages, pages whose bytes have never been acquired, then the oldest actual page
acquisitions. The six-hour evidence window is measured from each JPEG's retrieval
time. A 19-page edition is initially covered in five ordinary hourly runs; the
rotation refreshes the older pages rather than repeatedly selecting pages 2–5.
This is a throughput bound under hourly execution, not a claim that cron runs are
guaranteed or that acquired pages have been visually reviewed.

Only a small immutable public metadata file is committed:

`data/external-page-manifests/food-basics/<start>_<end>/<sha256>.json`

It contains the edition, observed inventory URL and HTML hash, all actual original
URLs, and each acquired page's byte count, SHA-256, true acquisition timestamp and
GitHub run/artifact/member reference. An unacquired page has `acquisition: null`.
The source-evidence record adds an `original_pages` reference to this manifest;
the existing candidate/archive format and comparison semantics remain unchanged.
All market, coverage, quality, publication and mail authority flags remain false.

Original JPEGs are **not committed to Git**. They are saved unchanged, alongside
the exact manifest, in an Actions artifact named
`food-basics-original-pages-<actual-run-id>-<actual-run-attempt>`. Each page is
bounded to 8 MiB and a bundle contains at most five pages. Artifacts are retained
for 30 days. Upload succeeds before the workflow pushes a manifest that refers
to that bundle. An artifact upload does not prove the metadata push succeeded;
the native reviewer must pin and verify the real remote commit independently.

### Native consumption without retailer DNS

1. Read the in-date source evidence from a pinned repository commit. Fetch its
   exact `original_pages.manifest_path` and verify the filename/content SHA-256
   with the standalone `source_artifacts.py inspect` command. A metadata record
   alone does not prove that the original bytes are available or current.
2. For the requested logical page, use its actual `artifact.run_id` to list run
   artifacts. Match the exact recorded artifact name, run and attempt; require a
   non-expired artifact and retain the provider-returned artifact ID. Do not guess
   an artifact ID or select the newest similarly named artifact.
3. Download that exact ID using the connected GitHub `download_workflow_artifact`
   action. Its returned reusable file reference provides a supported download URL
   for the ZIP; materialize those actual returned bytes in the private workspace.
   The Auto Project connector's base64 artifact download is an alternative only
   for artifacts within its actual size limit. Do not send a large ZIP through a
   text result or fabricate a successful binary download.
4. Run the pinned standalone decoder against the manifest and actual ZIP:

   ```sh
   python source_artifacts.py extract /private/ACTUAL_MANIFEST_SHA256.json \
     /private/provider-downloaded.zip --pages 3 4 --output-dir /private/originals
   ```

   Fetch one artifact per referenced run as needed. A newer manifest can refer to
   a page from an earlier artifact; the decoder requires the exact same page URL,
   acquisition timestamp, hash, size and artifact identity in both records. It
   verifies every JPEG in the bounded ZIP and rejects traversal, extra members,
   symlinks, duplicate names, inconsistent counts, wrong editions and bad hashes.
5. Visually inspect the extracted originals and use their original acquisition
   timestamps in research receipts. Downloading or decoding an old artifact does
   **not** refresh source age. Package details, Kingston applicability, omission
   review and all downstream quality checks remain the native reviewer's work.

If the provider reports an expired, deleted or missing artifact, preserve that
blocker. A bounded dispatch of the existing collection workflow can request the
missing original pages with `source_pages`, such as `3,4` (at most four numbers).
That produces a new actual acquisition and artifact; a copied image or changed
timestamp is not recovery. Apply the existing deduplicated dispatch policy before
requesting a catch-up. The optional `recovery_key` is a 32-character public hex
identifier, and the run name is exactly `Food Basics recovery <key>` when present.
Neither input creates another schedule or authorizes publication or mail.

The legacy standalone collector still supports candidate-only acquisition when
all Actions metadata is absent. Partial Actions metadata fails closed. The live
workflow invokes `--require-source-artifacts`, so a misconfigured runner cannot
silently fall back to that legacy path.

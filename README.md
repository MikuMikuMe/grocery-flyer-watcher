# Grocery Flyer Watcher

Location-configurable retailer flyer and deal monitoring with public reports and private
notifications. The application is **not tied to Kingston, Metro, ChatGPT or an AI provider**.
The supplied profiles watch **Metro, Shoppers Drug Mart, Rexall, Staples, Food Basics,
Walmart and Costco in Kingston, Ontario**. Moving cities means changing matching profiles
and source URLs. The current price model supports **Canadian dollars only**.

## Notification policy: checks are not emails

The configured schedule is a checking cadence, not an email frequency. Email
requires BOTH a verified advertised-offer change relative to an established baseline
AND genuinely useful verified value, followed by validity and recipient-specific duplicate
checks. Send once per qualifying change per authorized recipient. Practical everyday value
and modest verified savings can qualify; no exceptional-discount threshold is imposed.
For Staples, the named Deals/Clearance Centre sources also qualify; a product need not
appear in a flyer. Costco's Ontario regular-warehouse savings/booklets are its flyer-equivalent
sources. A changed source with no useful value does not qualify for email.

Initialize new retailer/source baselines silently. Do not email for routine checks,
unchanged or weak sources, source errors, setup or configuration changes. Routine ChatGPT
output is also suppressed without a qualifying update. Separate test emails require a
fresh explicit request. See [notification and retry rules](automation/runbook.md).

These gates are applied by the connected task. Standalone collectors/agents must apply
the same rules before enabling SMTP. A report or working transport is not evidence of
a qualifying change. Source/configuration changes preserve a task's enabled/paused state.

## Shopping roundups: 8-10 assessed offers per changed retailer

Each qualifying changed retailer/flyer gets **8-10 distinct assessed entries**, rather
than a one-item alert or a shared limit across all stores. Three qualifying retailers
mean 24-30 entries per recipient across their retailer digests. Most entries should be
useful buys, including modest savings and sensible everyday purchases.

Use **Best buys**, **Worth buying** and **Not worth treating as headline bargains**
sections. The last section counts within the same 8-10 total. Research broadly enough
to support that coverage; never invent offers or exaggerate weak value to fill it.
Useful continuing offers can appear in a qualifying new edition's roundup without
being mislabelled new price reductions or creating an independent duplicate alert.

Emails use compact product/pack, cash-price, comparison and essential-condition entries,
with actual dates and a public report link. No generic closing liability disclaimer or
private selection rationale. Actual shopping preferences stay in private runtime settings.
See the authoritative [digest contract](docs/DIGEST.md) and
[structure-only template](automation/digest-template.md). Formatting changes never
resend already-handled editions. The connected task uses this contract; the template
is not an automatically installed replacement for the legacy CLI's archival formatter.

## Enabled watches

`config/profiles.toml` lists enabled retailer profiles and independent baseline paths:

| Retailer | Profile | Dated-flyer baseline |
| --- | --- | --- |
| Metro | `config/watch.toml` | `data/latest.json` |
| Shoppers Drug Mart | `config/shoppers.toml` | `data/shoppers-drug-mart/latest.json` |
| Rexall | `config/rexall.toml` | `data/rexall/latest.json` |
| Staples | `config/staples.toml` | `data/staples/latest.json` |
| Food Basics | `config/food-basics.toml` | `data/food-basics/latest.json` |
| Walmart | `config/walmart.toml` | `data/walmart/latest.json` |
| Costco | `config/costco.toml` | `data/costco/latest.json` |

Food Basics and Walmart are independently monitored, not merely comparison sources.
Existing price comparisons in other reports are not baselines for newly enabled profiles.
Walmart source checks distinguish Ontario store offers from online/Marketplace prices.
Costco checks distinguish warehouse prices from online/Same-Day prices, verify membership
conditions and compare bulk unit prices with full cash outlay. A coupon's 'SAVE' amount
is not a purchase price. When full warehouse pricing is unverified, keep accurately labelled
source observations separately rather than fabricating a dated cash-price snapshot.
See [Food Basics rules](docs/FOOD_BASICS.md), [Walmart rules](docs/WALMART.md) and
[Costco rules](docs/COSTCO.md). Setup never creates fake or immediately emailed baselines.

### Staples: all categories, flyers plus deals and clearance

Always inspect the official flyer hub AND these collections:

- [Deals Centre](https://www.staples.ca/collections/staples-deals-centre)
- [Clearance Centre](https://www.staples.ca/collections/staples-clearance-centre-7922)

**No category allowlist.** Chairs, cleaning supplies, candies, snacks, household goods,
electronics and other categories are all eligible. Examples are not filters. Follow
accessible pagination and rank verified value rather than restricting departments.

Apply privately configured home-store and fulfillment preferences before recommending
a purchase channel. Do not assume the site's default store, online price or national
inventory establishes local applicability. Online-only offers are actionable only when
private preferences allow that channel and its conditions are verified. Personal settings
stay private; public retail and purchase-condition facts may be cited as evidence.

New collection sources initialize silently. Deduplicate identical offers across sources,
and do not treat reordering, partial coverage or newly noticed old products as new deals.
Undated collection observations use separate public Markdown ledgers under
`reports/staples/collections/`; never invent a flyer expiry to fit them into dated JSON.
The existing CLI does not automatically consume those ledgers: the connected task or a
replacement collector/orchestrator implements this policy. See [Staples rules](docs/STAPLES.md).

See also [Shoppers rules](docs/SHOPPERS.md), [Rexall rules](docs/REXALL.md), and
[multiple-profile operation](docs/MULTI_PROFILE.md). The digest contract takes precedence
on lineup size and presentation. Setup never fabricates prices.

## What runs independently today

- A Python 3.11+ CLI with no third-party runtime dependencies.
- Verified dated-flyer JSON and external-command collector adapters.
- Region/source/date validation, unit-price reports, persistent duplicate detection,
  pending-delivery retries, dry runs, local/Git publication and TLS SMTP transport.
- Cron instructions, systemd templates and an agent handoff in `AGENTS.md`.
- Compatible original `python -m metro_flyer_watch` commands.

**Boundary:** no universal live flyer/collection scraper or AI service is bundled.
A collector must inspect sources, verify items and assess value. The core validates
structure/consistency, not the truth of a price. A new scheduler does not supply a
browser, credentials, undated-collection adapter or equivalent deal-analysis intelligence.
The public digest contract specifies agent/orchestrator behavior, not new research code.

## Quick start

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install .
grocery-flyer-watch validate data/latest.json
grocery-flyer-watch report data/latest.json
python -m unittest discover -s tests -v
```

Historical files are not a claim that saved prices are current. The runner rejects
expired flyers for new delivery. Use the matching profile for freshly verified dated JSON:

```sh
grocery-flyer-watch run --config config/watch.toml --input /path/to/metro.json --dry-run
grocery-flyer-watch run --config config/shoppers.toml --input /path/to/shoppers.json --dry-run
grocery-flyer-watch run --config config/rexall.toml --input /path/to/rexall.json --dry-run
grocery-flyer-watch run --config config/staples.toml --input /path/to/staples.json --dry-run
grocery-flyer-watch run --config config/food-basics.toml --input /path/to/food-basics.json --dry-run
grocery-flyer-watch run --config config/walmart.toml --input /path/to/walmart.json --dry-run
grocery-flyer-watch run --config config/costco.toml --input /path/to/costco.json --dry-run
```

Configure a trusted `collector` argv in each private TOML before running without `--input`.
Defaults deliberately contain no collector, no email and no Git push. Missing setup fails
rather than inventing offers. The CLI accepts one profile at a time; the registry is for
orchestration. See the sequential VM example in `docs/MULTI_PROFILE.md`.

## Configuration and privacy

Change market, retailer, timezone and matching sources together when moving. Each profile
has separate private state and scoped public archives. One unchanged/failed profile must
not suppress the others. Prefer official store sources and cross-check beyond Flipp.

Standalone SMTP reads addresses and credentials from environment variables. Keep actual
shopping/store/fulfillment preferences, private state, caches and delivery logs outside
a public checkout. Do not print private ranking context in reports or emails. Public
schema/privacy checks are guardrails, not proof arbitrary text is safe. Review exact
public paths. Connected Gmail settings remain private.

## Architecture

`Scheduler -> Profile registry -> Source collector -> Validation / change detection -> Public archive -> Private delivery`

Schedulers are interchangeable: ChatGPT, cron, systemd or another agent. Publication and
delivery have separate state so a failed email is not forgotten after a successful public
commit. Current/preview editions and collection observations remain distinct; identical
material offers across sources must not produce duplicate messages.

See [deployment and dated-JSON contract](docs/PORTABILITY.md),
[agent instructions](AGENTS.md), [runbook](automation/runbook.md),
[digest contract](docs/DIGEST.md) and [Staples rules](docs/STAPLES.md).

## Repository identity

Canonical repository: [MikuMikuMe/grocery-flyer-watcher](https://github.com/MikuMikuMe/grocery-flyer-watcher).
Stable repository ID `1435089073` survives the completed in-place rename. Resolve that ID
for future name changes. History, reports and public visibility are preserved.

The installed CLI remains `grocery-flyer-watch`, the Python package `grocery_flyer_watch`,
and existing service names/deployment paths remain unchanged for compatibility.

## Operational diagnostics

Opt-in `FLYER_DIAGNOSTICS=1` adds private structured stage/error logs across the pipeline
without changing validation or retry policy. See [diagnostics and failure interpretation](docs/DIAGNOSTICS.md).
Logs never prove provider delivery and must not be published. Offline regression tests cover
safe logging, interruptions, pipeline failures and existing no-duplicate delivery behavior.

### Evidence-first recovery for the native ChatGPT task

The connected task can use the optional offline [advertising-fact ledger and work-ticket](docs/ADVERTISED_FACTS.md) to preserve actual factual product observations between hourly runs and to choose a finite next action. These modules do not scrape live sources or authorize publication/Gmail; the existing market, full-flyer, change/value, quality and separate-recipient safeguards still apply. They add no scheduler or sender.

The current [private research receipt protocol](docs/RESEARCH_PROGRESS.md) saves bounded
read-only work independently of legacy shared-journal recovery. Actual private upload and
byte-exact readback are required before the next run uses a receipt. Local files, green CI
and scheduler completion do not establish saved progress or a completed flyer review.
The [Food Basics external pilot](docs/EXTERNAL_COLLECTION.md) retains immutable candidate
snapshots and public acquisition health separately; candidate observations remain unverified
until the native reviewer performs the source, market, coverage and quality checks.

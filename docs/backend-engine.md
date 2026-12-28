# Backend Engine Notes

## Product and implementation contracts

- Preserve evidence provenance. New integrations need evidence for each charger,
  price, availability, review and start method. Keep charging and parking claims
  independent.
- Use native frameworks on iOS. Justify added frontend dependencies.
- Keep user content and private evidence out of Git. Preserve source evidence and the
  candidate, delta and canary promotion workflow in [DEPLOY.md](../DEPLOY.md).
- Use generated QA receipts and keep failures. Follow the
  [product subscription gates](../GOAL_CONTRACT.md#6-subscription-design).

## Engine Contract

When changing evidence semantics, update the shared
[station-truth cases](../contracts/station_truth_cases.json) and verify Python, web
and iOS. Evaluate labels and price filters against the authority of each claim.

## Retired station IDs

Use a retirement only for a documented upstream correction or removal after checking
the references to the original ID. Saved places and community history are keyed
by ID. Supply evidence and approval in the
[retirement list](../data/station_id_retirements.json), then review it in Git.
Reconcile stale or unmet entries with the upstream evidence before removing or
amending them.

## Regional open-data registries

The Catalonia, Navarra and Castilla y León registries corroborate directory facts.
Castilla y León data was last updated in 2022 at the time of review. On the
2026-10-24 production dataset the three registries corroborated 1,389 stations,
added 399 and reduced the single-source share from 86.7% to 80.1%.

## Etecnic public charger map

Etecnic's aviso legal reserves redistribution. The owner accepted this risk for
collection on 2026-10-24. The grant `etecnic-owner-policy-reuse` in the
[structured source policy](../data/source_policy_exclusions.json) is revocable.

## Zunder public location map

Zunder's terms had yet to be reviewed when the owner approved collection on
2026-10-24, recorded as `zunder-owner-policy-reuse`. Its detail request budget
reflects observed HTTP 429s after a handful of quick requests.

## Crawlable pages

Owner decision, 2026-10-24. Treat indexed pages as attributable Spanish directory
evidence. Send drivers to the app for current status.

## Public-source transport

Provider access or collection permission does not establish a reuse licence.
Honor source-rights holds and upstream refusals. Authenticated scraping, login
bypass, app-token extraction, traffic interception and CAPTCHA bypass are excluded.

The [structured source policy](../data/source_policy_exclusions.json) records
exclusions and rights restrictions. The two read-only POST exceptions in
[scripts/source_transport.py](../scripts/source_transport.py) require a separate
owner decision and reviewed guard changes to expand. Feníe's redistribution
basis is owner-attested. Provider login, charging and payments require separate
authorization. Keep price-only annotations within the reviewed
[price evidence](price-evidence.md) scope.

## Diagnostics

Use `meta.engine` and `/api/source-health` to investigate differences between
directory coverage, source degradation and route-ready inventory.

## Endolla and Spirii status overlay

The shared runtime overlay keeps HTTP discovery, client presentation and read-only
MCP on the same station evidence. An offline-only fetch leaves the data stale.
A separate endpoint or ranking introduces a second decision path.

A shared dataset URL identifies the dataset, not a particular site. Treat a port's
last-change time as a transition, not a heartbeat. Endolla supplies validation
evidence without a publication SLA. Keep Endolla's CC BY 4.0 attribution and
Spirii's operator credits. Spirii's reuse basis is owner approval.

The design sample had 32 Spanish Spirii sites and 102 charging points. Six sites
had no points, so 26 sites contributed live rows to that sample.

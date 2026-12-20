# Volta Go

A free-first EV charging decision tool with worldwide directory support. Web and iOS
show charging price, parking conditions, freshness, and provenance.

Live app: [voltago.app](https://voltago.app). The worldwide expansion in this checkout
is a local candidate, not evidence of a production rollout. Live integrations retain
their regional coverage; a directory record does not establish current availability.

This repository ships a small sample of charger records so tests and local runs
work offline. Build the full dataset from public sources with
`python3 scripts/ingest_sources.py`; see [data/README.md](data/README.md).

For worldwide candidates, use `python3 scripts/build_global_intelligence.py
--all-countries --sources ocm`. The build preserves its baseline, records per-source
coverage and licences, and never promotes itself. See the [worldwide source matrix
and runbook](docs/global-coverage.md) for additional adapters, validation and local serving.

## Run locally

Match the versions in `.python-version`, `.node-version` and `package.json`.
From the repository root:

```bash
npm --prefix frontend ci
npm --prefix frontend run build
PORT=8773 PYTHONPYCACHEPREFIX=/tmp/volta-pycache python3 -u server.py
```

Open `http://127.0.0.1:8773`. Build the frontend before starting the server, even
for API development: startup requires `frontend/dist`.

For frontend development, keep that backend running and use a second terminal:

```bash
VITE_API_TARGET=http://127.0.0.1:8773 npm --prefix frontend run dev
```

Vite normally serves `http://127.0.0.1:5183`; check its output for the actual port.
Its default API target, without the override, is port 8799.

### Your EV

The web and iPhone clients include an owned-vehicle panel with battery readings,
remaining energy, range, car photos and a planning charge target. Manual readings
work without a provider account; live linking uses owner-authorized Smartcar access.
Station details estimate energy, minimum charging time and verified euro charging
cost without changing station availability decisions.

Live linking requires a configured Smartcar application, approved network access,
and an owner's supported vehicle account. Read [vehicle connection setup and data
semantics](docs/vehicle-connection.md). No provider credentials are included.

## Verify the affected work

| Change | Check |
| --- | --- |
| Python behavior | `python3 -m unittest discover -s tests -p 'test_<area>.py'` |
| Frontend behavior | `npm --prefix frontend run test -- src/lib/<area>.test.ts` |
| Combined offline check | `./scripts/verify.sh` |
| Offline check plus frontend lint/build | `./scripts/verify.sh --full` |
| Browser/API behavior | Run the relevant `scripts/qa_*.js` or `scripts/qa_*.py` against the built app |
| Web map, worker, graphics fallback | `node scripts/qa_maplibre_runtime.js http://127.0.0.1:8773` |
| Native iOS | Follow [ios/README.md](ios/README.md) for the relevant build/test target |
| Documentation | Check changed links/commands and run `git diff --check` |

Substitute the affected test filename in focused commands. Run the broader suite
when integration risk warrants it; offline verification does not include browser,
external-source, native, or manual evidence.

[PR CI](.github/workflows/verify.yml) runs a focused, deterministic map check.
Use the full browser regression suite to verify broader journeys.

Install the root browser tooling and run the relevant QA scripts:

```bash
npm ci
python3 scripts/qa_smoke.py
python3 scripts/qa_regression_suite.py --base-url http://127.0.0.1:8773
```

Check each QA script's arguments and output path before running it: some regenerate
reports under `qa/`, which stay local (see `.gitignore`). Browser setup and selectors are documented in
[docs/spa-dom-contract.md](docs/spa-dom-contract.md). Production release verification
is described in [RELEASE_RUNBOOK.md](RELEASE_RUNBOOK.md).

### Refresh source-bound QA receipts

Finish changes and build before recording source-bound evidence. Run the generators
from the repository root with the built app running at `http://127.0.0.1:8773`.
Keep the previous evidence before the generators replace the `latest` files:

```bash
volta_qa_snapshot="$(mktemp -d /tmp/volta-qa-before-refresh.XXXXXX)"
cp -R qa "$volta_qa_snapshot/"
npm ci
npm --prefix frontend ci
npm --prefix frontend run build
```

Refresh the local candidate packet, then generate an explicitly partial bootstrap
receipt to break the suite's dependency on its previous receipt:

```bash
python3 scripts/qa_field_test_packet.py --base-url http://127.0.0.1:8773 --require-candidate-match --out qa/field-test-candidates.md
python3 scripts/qa_field_packet_freshness.py --base-url http://127.0.0.1:8773 --out qa/field-packet-freshness-latest.json
python3 scripts/qa_manual_proof_status.py --out qa/manual-proof-status.json
python3 scripts/qa_regression_suite.py --base-url http://127.0.0.1:8773 --bootstrap-artifacts --skip-browser
python3 scripts/qa_completion_audit.py --out qa/completion-audit-latest.json
python3 scripts/qa_artifact_integrity.py --out qa/artifact-integrity-latest.json
python3 scripts/qa_completion_audit.py --out qa/completion-audit-latest.json
```

Inspect each exit status and report; resolve failures before advancing. Bootstrap
is partial evidence and cannot establish completion. Run the actual final gates
with source and build output unchanged:

```bash
./scripts/verify.sh --full
python3 scripts/qa_regression_suite.py --base-url http://127.0.0.1:8773
python3 scripts/qa_artifact_integrity.py --out qa/artifact-integrity-latest.json
python3 scripts/qa_completion_audit.py --out qa/completion-audit-latest.json
```

Preserve a failing run and report its `failed_ids`; do not replace its result by
hand or describe a partial run as green. After a failure, the artifact and
completion audits still provide useful diagnostics. Add `--include-external` only when external canaries are in scope.
Use `--strict` when you need the completion audit to require `complete=true`.

## Where to change behavior

| Behavior | Start here | Focused check |
| --- | --- | --- |
| Driver search, filters, result layout | [frontend/src/App.tsx](frontend/src/App.tsx), [components](frontend/src/components/), [discovery.ts](frontend/src/lib/discovery.ts) | Frontend discovery/format tests, then affected [browser contracts](docs/spa-dom-contract.md) |
| Visual tokens and motion | [index.css](frontend/src/index.css), [motion.ts](frontend/src/lib/motion.ts) | `python3 scripts/qa_accessibility_spa.py`, mobile/light/dark browser checks |
| Request cancellation and cache identity | [api.ts](frontend/src/lib/api.ts) | `npm --prefix frontend run test -- src/lib/api.test.ts` |
| Live authority, price, parking and routing | [station_truth.py](station_truth.py), [server.py](server.py), [shared fixtures](contracts/station_truth_cases.json) | `python3 -m unittest discover -s tests -p 'test_station_truth_contract.py'`; frontend format and native decision tests |
| Public-source transport and fallback | [server.py](server.py), [source_policy.py](scripts/source_policy.py) | `python3 -m unittest discover -s tests -p 'test_filter_ranking_correctness.py'` |
| Native discovery and filters | [SheetView.swift](ios/Volta/Volta/SheetView.swift), [DiscoveryControls.swift](ios/Volta/Volta/DiscoveryControls.swift), [DiscoveryFilters.swift](ios/Volta/Volta/DiscoveryFilters.swift), [AppState.swift](ios/Volta/Volta/AppState.swift) | `DiscoveryFilterTests` in Simulator; Python `test_ios_design_contract.py` |
| Native station facts and actions | [StationViews.swift](ios/Volta/Volta/StationViews.swift), [StationPresentation.swift](ios/Volta/Volta/StationPresentation.swift), [StationActions.swift](ios/Volta/Volta/StationActions.swift) | Native decision/presentation tests and affected Simulator journeys; see [ios/README.md](ios/README.md) |
| QA orchestration and source binding | [qa_regression_suite.py](scripts/qa_regression_suite.py), [qa_revision.py](scripts/qa_revision.py) | `python3 -m unittest discover -s tests -p 'test_regression_suite.py'`; regenerate receipts after edits |

## Project context

- [Product goals](GOAL_CONTRACT.md), [backend contracts](docs/backend-engine.md),
  and [UI design](docs/design-system.md).
- [Historical work index](plans/README.md). Verify current state from Git, CI
  and receipts tied to the candidate.
- [Frontend setup](frontend/README.md) and [iOS setup](ios/README.md).
- Use the dedicated checkout in [DEPLOY.md](DEPLOY.md) for data refresh. Preserve
  local community data, caches, QA receipts and unselected design assets.
- Execution guidance and project skills stay private.

## License

Copyright © 2026 arsiktech. All rights reserved. The source is published so people
can read it and follow development; no license to copy, modify or redistribute it
is granted. Charger data keeps the terms of its original sources (see
[data/README.md](data/README.md)).

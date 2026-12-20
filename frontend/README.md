# Volta Go — frontend

Place search and map navigation work worldwide. Actual charger and live-status
coverage depends on the loaded sources.

## Develop

The UI calls the Python API at `/api/*`. First run the installation/build steps in
[the root README](../README.md): the Python server requires `frontend/dist` even
when Vite serves the development UI. Then run both:

```bash
# 1) backend (API + data engine) — from the repo root
PORT=8799 python3 -u server.py

# 2) this app (Vite dev server, proxies /api -> :8799)
npm run dev            # http://127.0.0.1:5183
```

Override the proxy target with `VITE_API_TARGET` (e.g. `VITE_API_TARGET=http://127.0.0.1:8773 npm run dev`).

In-app feedback stays off unless `VITE_FEEDBACK_URL`, `VITE_FEEDBACK_APP`, and `VITE_FEEDBACK_KEY` are all set. Empty values are listed in `.env.example`.

## Verify changes

Keep evidence and filtering in pure modules so tests can cover decisions
independently of rendering. Use the [shared truth contract](../docs/backend-engine.md#engine-contract)
and [DOM contract](../docs/spa-dom-contract.md).

Use the [root verification commands](../README.md#verify-the-affected-work)
for the affected work. For changes to the coverage page, run
`node frontend/scripts/qa_coverage.cjs http://127.0.0.1:8773` from the repository root
against a built app. It uses source fixtures. Check affected journeys at mobile
and desktop sizes. Refresh [source-bound receipts](../README.md#refresh-source-bound-qa-receipts)
after changes to the candidate.

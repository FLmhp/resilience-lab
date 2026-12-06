# ResilienceLab UI

A small, host-faithful dashboard for the ResilienceLab Host REST/SSE API. It
reads the host's run state, verdict, assertions, reports and comparisons. The
browser never computes a verdict, assertion result or metric.

## Development

Requires Node.js 20.19+ (this repository is developed on Node 26) and npm.

```powershell
cd ui
npm ci
npm run dev
```

The dev server binds `127.0.0.1:5173` (strict port). The API base defaults to
`http://127.0.0.1:8000`; override it with `VITE_API_BASE`:

```powershell
$env:VITE_API_BASE = "http://127.0.0.1:8000"
npm run dev
```

The Host API enables CORS for `http://localhost:5173` and
`http://127.0.0.1:5173` only.

## Checks

```powershell
npm run typecheck
npm test
npm run build
```

`npm test` runs Vitest + React Testing Library (state/verdict badges, FAIL and
INVALID rendering, LIVE/REPLAY, SSE reconnect deduplication, host error-body
mapping, and protected/unprotected median and range rendering).

## HOST_ONLY mock

`test-support/mock-host.mjs` is local test support, not production code and not
QNX evidence. It serves the built `dist/` plus synthetic API responses from
`127.0.0.1:8010`:

```powershell
$env:VITE_API_BASE = "http://127.0.0.1:8010"
npm run build
npm run mock
# open http://127.0.0.1:8010
```

The mock serves the built UI. Build with the mock API base as shown; a
default build points at the real host on port 8000.

The mock labels itself `HOST_ONLY` in `/api/v1/health`; the dashboard then shows
a persistent striped mock banner. All runs, verdicts, metrics and reports from
this server are synthetic. Do not use them as live or QNX acceptance evidence.

Mock target controls (local only):

```powershell
# show the target OFFLINE state
Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8010/__mock/target `
  -ContentType application/json -Body '{"state":"DISCONNECTED"}'
```

## API base

Every runtime request goes to `VITE_API_BASE` (default
`http://127.0.0.1:8000`). There are no CDN requests, remote fonts, analytics or
telemetry. External account access is not required.

## Dependencies

Versions are pinned in `package-lock.json`; all packages come from the official
npm registry (`https://registry.npmjs.org/`) and use permissive licenses.

| Package | Version | License |
| --- | --- | --- |
| react, react-dom | 19.3.1 | MIT |
| yaml | 2.9.1 | ISC |
| vite | 7.3.8 | MIT |
| @vitejs/plugin-react | 5.2.0 | MIT |
| typescript | 5.9.3 | Apache-2.0 |
| vitest | 4.1.12 | MIT |
| jsdom | 27.4.0 | MIT |
| @testing-library/react | 16.3.3 | MIT |
| @testing-library/jest-dom | 7.0.1 | MIT |
| @testing-library/user-event | 14.6.14 | MIT |
| @types/react, @types/react-dom | 19.3.3, 19.3.0 | MIT |

Transitive packages are recorded in the lockfile. No package is installed
globally, from a CDN, or from an alternate registry.

## Data honesty notes

- `data_mode` (LIVE/REPLAY) is a persistent host-provided badge; a disconnected
  API changes the connection strip to OFFLINE instead of showing cached data as
  live.
- Run state and verdict are separate indicators. FAIL and INVALID never use the
  PASS tone.
- Unprotected-mode failed protected-only assertions are displayed with the host
  status plus an ADVISORY note; the host verdict remains authoritative.
- The timeline uses `mono_us` relative to `RUN_START.start_us`, real events and
  an honest empty state. No values, events or axes are invented.
- Evidence entries show the host paths and SHA-256 values; raw evidence stays in
  the host run directory and is not fetched through arbitrary paths.

# Mohawk Fabric operator dashboard (`gui/`)

A minimal, read-only operator dashboard for the Mohawk Fabric Gateway. It shows
Gateway health/readiness, the node registry, active jobs (with an audit-tail
fallback), plugin status, FL Beta round state, and Prometheus-style metrics.
Vanilla HTML/CSS/JS — no build step, no runtime dependencies, no framework, no
AGPL/plugin code. The optional AF_XDP plugin is never required.

![dashboard mock](screenshots/dashboard-mock.png)

The screenshot above is from the mock API (headless Chromium). Regenerate with
`python3 gui/smoke_test.py --browser` (needs `playwright` + Chromium).

## Start the dashboard (mock mode, no Gateway required)

```sh
make gui-dev
# or: python3 gui/mock_server.py --port 8011
```

Open <http://127.0.0.1:8011/>. The mock `/health` returns `"mock": true`, so the
dashboard automatically uses the demo key `demo-key` (printed by the server and
documented here). Mock data: 3 nodes (2 healthy, 1 unhealthy), 3 active jobs, an
unconfigured optional plugin, a running 2/3 FedAvg round, and Prometheus metrics.

Stop it with `Ctrl-C`. The mock server is Python standard library only; it stores
state in memory and must not be exposed to a network. `demo-key` is not a secret.

## Start against a live Gateway

The dashboard is same-origin by default: it calls `/health`, `/ready`,
`/version`, `/metrics`, `/api/*` relative to the page origin. Two supported ways:

1. **Gateway serves the UI and proxies the API** (preferred). Serve `gui/` at
   `/` on the Gateway and proxy `/health`, `/ready`, `/version`, `/metrics`, and
   `/api/*` to the Gateway's own handlers. Open `http://127.0.0.1:8000/`.
2. **Static UI + proxy** (works before Gateway static routing exists):

```sh
make gui-dev GATEWAY_URL=http://127.0.0.1:8000
# or: python3 gui/mock_server.py --upstream http://127.0.0.1:8000 --port 8011
```

Open <http://127.0.0.1:8011/>, open **Settings**, paste the Gateway API key, and
choose **Save & connect**. The default auth header is `X-API-Key`; the dropdown
switches to `Authorization: Bearer <key>` if your Gateway deployment expects
that. The key is kept in this tab's session storage only and is never logged or
committed.

Opening `index.html` via `file://` is not supported (fetch/CORS and absolute
API paths). Use one of the servers above.

## Auth

The Gateway accepts either header (both are documented in `docs/API.md`):

```
X-API-Key: <api-key>
Authorization: Bearer <api-key>
```

The UI sends whichever header you select in Settings. A missing/wrong key yields
401 and an inline panel message; the dashboard never retries with a different
credential. Keys are never written to the repo, logs, or the URL.

## Endpoints used by the dashboard

All `/api/*` calls require the API key unless noted. Base URL is blank for same
origin.

| Endpoint | Auth | Fields the UI reads |
| --- | --- | --- |
| `GET /health` | none | `status`, `service`, `version`, `mock` (mock flag) |
| `GET /ready` | none | `status`, `reason`, `healthy_nodes`, `total_nodes` |
| `GET /version` | none | `version`, `contract_version` |
| `GET /metrics` | none | Prometheus text; UI parses numeric series and shows the top 25 plus raw exposition |
| `GET /api/nodes` | key | `nodes[]` with `node_id`, `url`, `transport`, `max_layers`, `max_model_bytes`, `cpu_cores`, `ram_bytes`, `healthy`, `last_checked`; top-level `count` |
| `GET /api/jobs` | key | `jobs[]` with `job_id`, `model_id`, `node_id`, `status`, `created_at`, `started_at`, `tokens_per_second`, `error`; top-level `count`. Active statuses are shown; completed/failed rows are filtered. |
| `GET /api/audit?limit=10` | key (and `X-Admin-Key` if `GATEWAY_ADMIN_KEY` is set) | `entries[]` with `timestamp`, `request_id`, `method`, `path`, `status`, `duration_ms`, `model`, `node_id`, `error_code`. Used only as the fallback when `/api/jobs` is 404; rows are labeled **Recent requests**, not jobs. |
| `GET /api/plugin/status` | key | `configured`, `transport`, `required`, `note` (optionally `fallback`) |
| `GET /api/federation/status` | key | `enabled`, `state`, `coordinator`, `healthy`, `coordinator_status`; a round may be at top level, under `coordinator_status.round`/`rounds`, or in a `rounds` array |
| `GET /api/federation/rounds/latest` | key | a round object (or `{"round": {...}}`); used when `/api/federation/status` has no round |

Round fields read: `round_id`/`id`, `status`, `strategy`, `base_model`,
`dimension`, `f`, `m`, `participants[]` (strings or `{client_id}` objects),
`accepted`/`expected` or `updates_received`/`updates_expected`, `created_at` or
`started_at`, `updated_at`, `digest`/`artifact_digest`, `error`.

### Known Gateway gap: `/api/jobs` and FL round detail

`docs/API.md` and the current Gateway do **not** define `GET /api/jobs` or a FL
round-detail endpoint. The dashboard handles that explicitly:

- Jobs: if `/api/jobs` returns 404, it falls back to `/api/audit?limit=10` and
  renames the panel **Recent requests**, with a note explaining the difference.
- FL: if `/api/federation/status` has no round, it tries
  `/api/federation/rounds/latest`; if that is 404, the panel shows the
  enabled/state plus "no active round detail is exposed" and guidance.

To remove the fallbacks, add these to the Gateway (API key, no admin key):

```
GET /api/jobs
  -> 200 {"jobs":[{job_id,model_id,node_id,status,created_at,started_at,
                 tokens_per_second,error}...],"count":N}

GET /api/federation/rounds/latest
  -> 200 {round_id,status,strategy,base_model,dimension,f,m,participants,
          accepted,expected,created_at,updated_at,digest,error}
```

`/api/audit` is admin-only when `GATEWAY_ADMIN_KEY` is set; this UI does not
send `X-Admin-Key`, so in that deployment the jobs/audit panel will show 401
until either `/api/jobs` exists or an admin-key field is added.

## Build and smoke checks

```sh
make gui-build      # py_compile both Python files, node --check both JS files, asset presence
make test-gui       # starts the mock on an ephemeral port and runs 10 HTTP/HTML assertions
python3 gui/smoke_test.py            # same, standalone
python3 gui/smoke_test.py --browser  # + headless Chromium render + screenshot (optional)
```

`--browser` requires the Python `playwright` package and an installed Chromium;
without it the browser check prints `SKIP` and the HTTP assertions still pass.
The screenshot default is `gui/screenshots/dashboard-mock.png`.

The smoke test starts `gui/mock_server.py` on an ephemeral port, checks the
served HTML/JS/CSS (self-contained, no external URLs), public endpoints, 401
without/wrong keys and 200 with `X-API-Key` and `Authorization: Bearer`, the
nodes/plugin/federation/jobs/audit JSON shapes, and the 404 path. With
`--browser` it also waits for the rendered rows, asserts the round id, and
writes the screenshot.

## Files

- `index.html` — dashboard markup and settings panel.
- `css/styles.css` — responsive operator theme, status pills, tables.
- `js/api.js` — tiny Gateway client: base URL, auth header, 404-only path
  fallback, error kinds.
- `js/app.js` — rendering, per-panel error/retry, auto-refresh, session-storage
  config, FL round extraction, Prometheus parsing.
- `mock_server.py` — stdlib static + mock API, or `--upstream` proxy to a live
  Gateway. Mock auth is `demo-key` (or `--api-key`).
- `smoke_test.py` — headless HTTP/HTML smoke (optional `--browser` screenshot).
- `screenshots/dashboard-mock.png` — generated screenshot (not required to run).

## Troubleshooting

- **401 on every panel**: missing/wrong key, or the Gateway requires
  `X-Admin-Key` for `/api/audit` because `GATEWAY_ADMIN_KEY` is set.
- **404 on jobs**: expected until `/api/jobs` exists; the panel falls back to
  audit and says so.
- **404 on FL round**: expected until `/api/federation/rounds/latest` (or a
  round in `/api/federation/status`) exists; the panel says so.
- **Blank/cached page**: hard-refresh; the dashboard uses `cache: no-store`.
- **Cannot reach host**: check the Gateway URL/port in Settings and that the
  process is running. If the UI is hosted on a different origin than the
  Gateway, use the proxy mode or have the Gateway serve the static assets and
  proxy `/api/*` (CORS is not required then).
- **Mock shows stale data**: restart it; all mock state is regenerated per
  request with live timestamps.

## Security notes

Read-only: the dashboard never starts jobs, creates rounds, or calls
`/v1/chat/completions`. It does not load or require the AGPL plugin. Keep the
Gateway bound to loopback/private network, serve the UI over HTTPS when crossing
a trust boundary, and clear session storage (or close the tab) when finished.
Do not expose `mock_server.py` publicly; it is a test double with a non-secret
demo key.
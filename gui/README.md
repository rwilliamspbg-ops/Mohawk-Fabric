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
`/version`, `/metrics`, `/api/*` relative to the page origin.

The standalone Gateway does **not** serve static files: its catch-all returns
`404 {"error":{"code":"not_found","message":"unknown endpoint: /"}}` for `/`,
`/index.html`, and assets. So the supported live path is a static UI plus a
proxy in front of the Gateway:

1. **Static UI + proxy** (tested): run `gui/mock_server.py --upstream
   http://127.0.0.1:8000` (or `make gui-dev GATEWAY_URL=http://127.0.0.1:8000`)
   and open `http://127.0.0.1:8011/`. The proxy serves the local `gui/` files
   and forwards `/health`, `/ready`, `/version`, `/metrics`, and `/api/*` to the
   Gateway, including its 401/404 responses.
2. **Your own reverse proxy**: serve `gui/` statically and forward
   `/health`, `/ready`, `/version`, `/metrics`, and `/api/*` to the Gateway
   (e.g. nginx/Caddy). Same-origin, so no CORS is involved.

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

### Known Gateway gap: `/api/jobs` and FL round detail (observed)

`docs/API.md` and the current standalone Gateway do **not** define
`GET /api/jobs` or `GET /api/federation/rounds/latest`. Verified against a real
Gateway 1.0.2 (mock worker registered, one chat completion so the audit log has
entries), through the GUI proxy:

```
GET /api/jobs                      -> 404 {"error":{"code":"not_found","message":"unknown endpoint: /api/jobs",...}}
GET /api/federation/rounds/latest  -> 404 {"error":{"code":"not_found","message":"unknown endpoint: /api/federation/rounds/latest",...}}
GET /api/federation/status         -> 200 {"enabled":true,"state":"available","coordinator":"http://127.0.0.1:8081","healthy":true,...}
                                     # with FEDERATIOND_ADDR set and no round yet; no round object
GET /api/audit?limit=2             -> 200 {"count":2,"entries":[{... "request_id": ...}]}
```

With no `FEDERATIOND_ADDR`, `/api/federation/status` is
`{"enabled":false,"state":"disabled","reason":"FEDERATIOND_ADDR is not set"}`.
With `GATEWAY_ADMIN_KEY` set, `/api/nodes` and `/api/audit` return 401
`admin_unauthorized` for an API-key-only request (200 with `X-Admin-Key`); the
UI does not send `X-Admin-Key`, so strict deployments show the documented 401
note in the jobs/audit panel and 401 messages on operator panels instead of a
job stream. `/api/plugin/status` and `/api/federation/status` remain 200 with
the API key.

The dashboard handles the missing routes explicitly and never invents job/round
data:

- Jobs: if `/api/jobs` returns 404, it falls back to `/api/audit?limit=10` and
  renames the panel **Recent requests**, with a note explaining the difference.
- FL: if `/api/federation/status` has no round, it tries
  `/api/federation/rounds/latest`; if that is 404, the panel shows the
  enabled/state plus "no active round detail is exposed" and guidance.

These Gateway routes are not implemented here (out of scope for the GUI); they
are the follow-up if a first-class job stream/round detail is wanted. To remove
the fallbacks, add them to the Gateway (API key, no admin key):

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

## Live proxy verification (real Gateway)

`python3 gui/test_live_proxy.py` builds the real control plane, Gateway and
federationd, starts the mock worker, registers a node/model, serves `gui/` through
`gui/mock_server.py --upstream <gateway>`, and asserts the live matrix in two
modes:

* **trusted** (no `GATEWAY_ADMIN_KEY`): `/api/nodes` and `/api/audit` return 200
  with the API key; `/api/jobs` and `/api/federation/rounds/latest` return 404
  `not_found` (the Gateway routes do not exist); `/api/federation/status` returns
  200 enabled/available with no round object, exercising the GUI's round
  fallback; an unknown `/api/*` route returns 404; a request without a key
  returns 401.
* **strict** (`GATEWAY_ADMIN_KEY` set): `/api/nodes` and `/api/audit` return 401
  `admin_unauthorized` with the API key only, and 200 with API key + `X-Admin-Key`;
  `/api/jobs` and `/api/federation/rounds/latest` still 404.

It then runs `node gui/test_client_fallback.js --base <proxy> --key <key>`, which
executes the real `gui/js/api.js` + `gui/js/app.js` in a DOM stub and asserts the
fallbacks render (or show the strict-mode note) instead of inventing jobs/rounds.
Last observed: **33/33 checks, exit 0** (trusted + strict, federationd up, no
round), with `make test-gui` still 10/10 on the mock.

`node gui/test_client_fallback.js` alone (no `--base`) runs the same client
against live-shaped fixtures.

Note on `make test-gui`: it runs against `gui/mock_server.py`, which implements
both `/api/jobs` and `/api/federation/rounds/latest` so the dashboard can be
demoed. The 10/10 smoke therefore does **not** prove the real Gateway has those
routes; `gui/test_live_proxy.py` does, and it reports them as 404 `not_found`.

The browser check in `smoke_test.py --browser` requires Playwright + Chromium and
is optional; it was not available in the verification environment.

## Build and smoke checks

```sh
make gui-build      # py_compile both Python files, node --check both JS files, asset presence
make test-gui       # starts the mock on an ephemeral port and runs 10 HTTP/HTML assertions
python3 gui/smoke_test.py            # same, standalone
python3 gui/smoke_test.py --browser  # + headless Chromium render + screenshot (optional)
python3 gui/test_live_proxy.py       # real control plane + Gateway + federationd, trusted + strict
node gui/test_client_fallback.js     # client fallback against live-shaped fixtures (or --base/--key)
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
- `test_client_fallback.js` — runs the real `api.js`/`app.js` against
  live-shaped 404/200 fixtures (or a live proxy via `--base`/`--key`) and asserts
  the jobs/FL fallbacks and the strict-mode admin-key note.
- `test_live_proxy.py` — builds the real control plane/Gateway/federationd, runs
  the mock worker, and asserts the live trusted/strict proxy matrix plus the
  client fallback harness.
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
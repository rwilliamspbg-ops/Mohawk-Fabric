# Mohawk Fabric operator dashboard (`gui/`)

A minimal, read-only operator dashboard for the Mohawk Fabric Gateway. It shows
Gateway health/readiness, the node registry, recent completed jobs (audit-derived;
older Gateway builds fall back to the audit tail), plugin status, FL Beta round
state (or the defined no-round state), and Prometheus-style metrics.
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
documented here). Mock data: 3 nodes (2 healthy, 1 unhealthy), 2 recent completed attempts from
the mock audit ring (1 failed), an unconfigured optional plugin, a running
2/3 FedAvg round, and Prometheus metrics.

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
| `GET /api/jobs?limit=50` | key (and `X-Admin-Key` if `GATEWAY_ADMIN_KEY` is set) | `jobs[]` of recent **completed** attempts with `job_id` (the audit `request_id`), `model_id`, `node_id`, `status` (`completed`/`failed`), `created_at`, `started_at: null`, `duration_ms`, `tokens_per_second: null`, `error`, `http_status`, `worker_outcome`; top-level `count`, `source: "audit"`, `completed_only: true`. No queue/in-flight rows; throughput is not measured. Empty ring is `200 {"jobs":[],"count":0}`. |
| `GET /api/audit?limit=10` | key (and `X-Admin-Key` if `GATEWAY_ADMIN_KEY` is set) | `entries[]` with `timestamp`, `request_id`, `method`, `path`, `status`, `duration_ms`, `model`, `node_id`, `error_code`. Used only as the fallback when `/api/jobs` is 404 (older Gateway build); rows are labeled **Recent requests**, not jobs. |
| `GET /api/plugin/status` | key | `configured`, `transport`, `required`, `note` (optionally `fallback`) |
| `GET /api/federation/status` | key | `enabled`, `state`, `coordinator`, `healthy`, `coordinator_status`; a round may be at top level, under `coordinator_status.round`/`rounds`, or in a `rounds` array |
| `GET /api/federation/rounds/latest` | key | `{"enabled":true,"state":"available","coordinator":...,"healthy":true,"round": <round|null>,"reason":...,"source":...}`. A round is passed through only when the coordinator provides one; v1.0 `federationd` exposes no round listing, so `round` is normally `null` with a `reason` — never fabricated. |

Round fields read: `round_id`/`id`, `status`, `strategy`, `base_model`,
`dimension`, `f`, `m`, `participants[]` (strings or `{client_id}` objects),
`accepted`/`expected` or `updates_received`/`updates_expected`, `created_at` or
`started_at`, `updated_at`, `digest`/`artifact_digest`, `error`.

### Gateway routes for jobs/FL rounds (implemented)

Both routes are real Gateway endpoints now (API key; `/api/jobs` also requires
`X-Admin-Key` when `GATEWAY_ADMIN_KEY` is set, like `/api/audit`):

```
GET /api/jobs?limit=<n>
  -> 200 {"jobs":[{job_id, model_id, node_id, status, created_at,
                   started_at:null, duration_ms, tokens_per_second:null,
                   error, http_status, worker_outcome}...],
          "count":N,"source":"audit","completed_only":true,"limit":n,"note":...}
  status is completed | failed (failed when http_status >= 400 or worker_outcome
  is not "success"). Requests that never reached a worker (e.g. unknown model ->
  404 model_not_found) and non-chat entries are excluded. An empty ring is
  200 with "jobs":[] and "count":0, not 404. limit defaults to 50, caps at 1000;
  invalid values are 400 invalid_request.

GET /api/federation/rounds/latest
  -> 200 {"enabled":true,"state":"available","coordinator":<url>,"healthy":true,
          "round":<round|null>,"reason":"...","source":"coordinator ..."}
  The Gateway owns no FL state: it proxies the coordinator/control-plane status
  and passes a round through only when the coordinator provides one (under
  round/current_round/latest_round, coordinator_status.round/rounds, or a
  top-level rounds array). v1.0 federationd exposes no round listing
  (/v1/federation/status returns {"status":"ok"}), so the defined answer is
  round:null plus a reason; no round is fabricated. No coordinator configured:
  200 enabled:false/state:disabled/round:null. Unreachable coordinator: 503
  federation_unavailable with Retry-After: 2.
```

The dashboard uses the real routes when present and keeps a fallback only for
genuinely undefined routes (older Gateway builds):

- Jobs: if `/api/jobs` returns 404, it falls back to `/api/audit?limit=10` and
  renames the panel **Recent requests**, with a note explaining the difference.
  Auth failures (401, including strict-mode admin gating) are not retried on the
  audit path; the panel shows the admin-key note and "Jobs unavailable".
- FL: if `/api/federation/status` has no round, it tries
  `/api/federation/rounds/latest`; a 200 with `round: null` keeps the
  enabled/state plus "no active round detail", and a 404 (older build) does the
  same. A real round is merged in and rendered with progress/participants.

`/api/jobs` and `/api/audit` are admin-gated when `GATEWAY_ADMIN_KEY` is set;
this UI does not send `X-Admin-Key`, so in that deployment the jobs/audit panel
shows the documented 401 note (with a Retry button) instead of a job list.
`/api/federation/rounds/latest` and `/api/federation/status` remain 200 with the
API key.

## Live proxy verification (real Gateway)

`python3 gui/test_live_proxy.py` builds the real control plane, Gateway and
federationd, starts the mock worker, registers a node/model, serves `gui/` through
`gui/mock_server.py --upstream <gateway>`, and asserts the live matrix in two
modes:

* **trusted** (no `GATEWAY_ADMIN_KEY`): `/api/nodes` and `/api/audit` return 200
  with the API key; `/api/jobs` returns 200 with audit-derived completed jobs
  whose ids are cross-checked against `/api/audit` (newest row == newest chat
  completion, no non-chat rows); `/api/federation/rounds/latest` returns 200 with
  `round: null` plus an explicit no-listing reason (v1.0 federationd exposes no
  round listing); `/api/federation/status` returns 200 enabled/available with no
  round object; an unknown `/api/*` route returns 404; a request without a key
  returns 401.
* **strict** (`GATEWAY_ADMIN_KEY` set): `/api/nodes` and `/api/audit` return 401
  `admin_unauthorized` with the API key only, and 200 with API key + `X-Admin-Key`;
  `/api/jobs` is 401 with the API key only and 200 with the admin key;
  `/api/federation/rounds/latest` stays 200 with the API key (informational).

It then runs `node gui/test_client_fallback.js --base <proxy> --key <key>`, which
executes the real `gui/js/api.js` + `gui/js/app.js` in a DOM stub and asserts the
jobs route (200 audit-derived rows in trusted mode, 401 admin note in strict mode)
and the FL round (or the defined no-round state) instead of inventing jobs/rounds.
Last observed: **51/51 live proxy checks and 40/40 client checks (3 fixture scenarios + live trusted/strict), exit 0**
(trusted + strict, federationd up, no round), with `make test-gui` still 10/10
on the mock.

`node gui/test_client_fallback.js` alone (no `--base`) runs the same client
against live-shaped fixtures.

Note on `make test-gui`: it runs against `gui/mock_server.py`, which implements
both `/api/jobs` (audit-derived completed jobs) and `/api/federation/rounds/latest`
(round envelope) so the dashboard can be demoed. The 10/10 smoke therefore does
**not** prove the real Gateway has those routes or their shapes;
`gui/test_live_proxy.py` does, against a real Gateway built from
`control-plane/internal/gateway`.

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
- `test_client_fallback.js` — runs the real `api.js`/`app.js` against live-shaped
  fixtures (or a live proxy via `--base`/`--key`) and asserts `/api/jobs` 200
  audit-derived rows vs the 404 audit fallback, `/api/federation/rounds/latest`
  200 round vs the defined no-round state, and the strict-mode admin-key note
  instead of a fabricated job stream.
- `test_live_proxy.py` — builds the real control plane/Gateway/federationd, runs
  the mock worker, and asserts the live trusted/strict proxy matrix plus the
  client fallback harness.
- `screenshots/dashboard-mock.png` — generated screenshot (not required to run).

## Troubleshooting

- **401 on every panel**: missing/wrong key, or the Gateway requires
  `X-Admin-Key` for `/api/audit` because `GATEWAY_ADMIN_KEY` is set.
- **404 on jobs**: only on an older Gateway build without the route; the panel
  falls back to audit and says so. On a current Gateway, a 401 means the strict
  mode requires `X-Admin-Key` for `/api/jobs` (and `/api/audit`).
- **404 on FL round**: only on an older Gateway build; a current Gateway returns
  200 with `round: null` and a reason when the coordinator has no round listing
  (v1.0 `federationd` exposes none). The panel shows that defined no-round state
  rather than a fabricated round.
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
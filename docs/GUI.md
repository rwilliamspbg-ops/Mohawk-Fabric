# Gateway integration contract for the operator dashboard (`gui/`)

Status: **contract written against `docs/API.md` and the Gateway in
`control-plane/internal/gateway/server.go`**. The dashboard is read-only: it
never creates rounds, starts jobs, or calls `/v1/chat/completions`. It does not
require the AGPL AF_XDP plugin.

This file is the handoff for Agent A (Gateway) and the parent. The dashboard
lives in `gui/`; Agent B owns it. Gateway Go code is not modified by Agent B.

## 1. Serving the static UI and proxying the API

Preferred: the Gateway serves `gui/` and proxies the API itself, so the
dashboard is same-origin (no CORS, no duplicated credentials):

- `GET /` → `gui/index.html`
- `/css/styles.css`, `/js/api.js`, `/js/app.js` → matching files under `gui/`
  with correct MIME types (`text/css`, `text/javascript`).
- `/health`, `/ready`, `/version`, `/metrics` → Gateway handlers (public).
- `/api/*` → Gateway handlers, forwarding `X-API-Key` /
  `Authorization: Bearer` unchanged. Do not rewrite paths or strip auth.
- If the UI is hosted on a different origin, either enable CORS for those GET
  routes with the caller's origin or (better) proxy through the UI's origin.
  `file://` is not supported.

A tiny stdlib proxy exists for transition: `gui/mock_server.py --upstream
http://127.0.0.1:8000` serves `gui/` and proxies `/health`, `/ready`,
`/version`, `/metrics`, `/api/*` to the Gateway. It passes through 404s, which
is how the dashboard's job/FL fallbacks behave.

## 2. Routes the dashboard calls

| Route | Auth | Status in current Gateway | Dashboard behavior |
| --- | --- | --- | --- |
| `GET /health` | none | exists (`docs/API.md`) | health + mode (`mock` flag if present) |
| `GET /ready` | none | exists | readiness counts in health card |
| `GET /version` | none | exists | version/contract in health card |
| `GET /metrics` | none | exists (Prometheus text) | parsed top 25 series + raw |
| `GET /api/nodes` | API key | exists | nodes table |
| `GET /api/plugin/status` | API key | exists | plugin card |
| `GET /api/federation/status` | API key | exists, but returns only `enabled`/`state`/`coordinator_status` (federationd `/v1/federation/status` is `{"status":"ok"}`) | shows state; tries round endpoint below |
| `GET /api/jobs` | API key; admin-gated when `GATEWAY_ADMIN_KEY` is set (strict: 401 `admin_unauthorized`) | implemented (`{"count":N,"jobs":[...],"source":"audit","completed_only":true,"limit":<n>,"note":...}`) | completed-only audit-derived rows, newest first; no fabrication; limit default 50 / cap 1000, invalid limit 400 |
| `GET /api/federation/rounds/latest` | API key | implemented (`{"enabled","state","healthy","coordinator","round":null|<round>,"reason","source"}`) | coordinator status proxied; explicit `round:null` + reason (v1.0 has no round listing/detail); 503 `federation_unavailable` when unreachable |
| `GET /api/audit?limit=n` | API key + `X-Admin-Key` when `GATEWAY_ADMIN_KEY` is set | exists (`{"entries":[...],"count":N}`) | fallback job list; no admin header is sent by the UI |

### 2.1 Implemented in v1.0.4 (cleanup wave)

```
GET /api/jobs
  Auth: API key (no admin key); admin-gated (401 admin_unauthorized) when
        GATEWAY_ADMIN_KEY is set and the client omits X-Admin-Key
  200 {"count":N,
       "jobs":[
         {"job_id":"<audit request_id>","model_id":"...","node_id":"...",
          "status":"completed","created_at":"...","started_at":null,
          "duration_ms":null,"tokens_per_second":null,"error":"",
          "http_status":200,"worker_outcome":"success"}
       ],
       "source":"audit","completed_only":true,"limit":50,
       "note":"v1.0 Gateway has no job queue; tokens_per_second is not measured."}
```
Jobs are audit-derived, completed-only, newest first, default limit 50 / cap
1000; invalid limit (0, -1, non-numeric) is 400 `invalid_request`; `limit>1000`
caps to 1000; POST is 405 with `Allow: GET`; rejected/never-reached requests
are excluded. `tokens_per_second`/`duration_ms`/`started_at` are null in v1.0
(completion-only records; throughput not measured).

```
GET /api/federation/rounds/latest
  Auth: API key
  200 {"enabled":true,"state":"available","healthy":true,
       "coordinator":"http://127.0.0.1:<fed>",
       "round":null,
       "reason":"the v1.0 coordinator exposes no round listing (GET
                /v1/federation/status returns status only); no round detail is
                available, and none is fabricated",
       "source":"coordinator /v1/federation/status (proxied)"}
```
When the coordinator is unreachable the endpoint returns 503
`federation_unavailable`. v1.0 has no round listing/detail; the endpoint returns
the coordinator status or an explicit `round:null` + reason, never fabricated.

Do not change existing routes or the bridge contract; these are additive
routes. If `/api/jobs` is used, the audit fallback is unused but harmless.

## 3. Error/auth behavior expected by the UI

- 401 for missing/wrong API key on `/api/*`: the UI shows an auth message and
  does not retry with another credential. Both `X-API-Key` and
  `Authorization: Bearer <key>` are accepted by the current Gateway.
- 404 for an unknown route: the UI may try the documented fallback (jobs→audit,
  FL→rounds/latest). Other statuses (503) are surfaced as panel errors.
- `/metrics` is public; it must remain Prometheus text exposition (JSON is also
  tolerated by the parser).
- `/api/audit` returns `{"entries": [...], "count": N}`; the UI maps entries to
  pseudo-jobs with `status` derived from the HTTP status (2xx completed,
  4xx error, 5xx failed) and displays the request path/method as detail.

## 4. Build/test surface added by Agent B

Append-only Makefile targets at the end of the `Makefile` (existing targets
untouched):

```sh
make gui-build    # py_compile + node --check + asset presence
make gui-dev      # serve gui/ on :8011; mock API by default,
                  # or proxy to Gateway: make gui-dev GATEWAY_URL=http://127.0.0.1:8000
make test-gui      # start mock on an ephemeral port, run gui/smoke_test.py
```

`gui/smoke_test.py` asserts self-contained HTML/JS, public endpoints, 401
without/wrong keys, 200 with both auth headers, and the JSON shapes above.
`--browser` adds a headless Chromium render + screenshot
(`gui/screenshots/dashboard-mock.png`) when Python Playwright + Chromium are
installed.

## 5. Security constraints

- API keys are operator secrets: the UI stores the key in `sessionStorage` for
  the tab, never in the URL, logs, or repo. Do not commit keys or screenshots
  containing them (the mock screenshot uses `demo-key`, not a secret).
- The dashboard sends only GET requests to the control/API surface; it has no
  write actions by design.
- The mock server has a non-secret demo key and must not be exposed as a
  production control plane. Bind it to loopback.
- No AGPL code and no plugin dependency: the plugin card reports
  `required: false` / `configured: false` when the optional AF_XDP plugin is
  absent, and the core runs on `ggml-rpc`.

## 6. Verification status (as of 2026-12-29)

- `python3 gui/smoke_test.py`: **PASS (10 checks)** — self-contained UI,
  public endpoints, auth (401 without/wrong, 200 with both headers), nodes,
  plugin, FL status + round 2/3, jobs (new route), audit limit, 404.
- `make gui-build` and `make test-gui`: same checks via Makefile targets.
- Headless browser screenshot: `gui/screenshots/dashboard-mock.png` (when
  `--browser`/browser harness is available).
- Live Gateway run: against a real Gateway with a test key and one registered
  node, `/health` 200, `/api/nodes` 200 (1 node), `/api/plugin/status` 200
  (`configured:false`, `required:false`), `/api/federation/status` 200
  (`enabled:false`, disabled), `/api/jobs` 200 (audit-derived, completed-only,
  real chat-completion request id), `/api/federation/rounds/latest` 200 with
  `round:null` + explicit reason (or the round when the coordinator exposes
  one), `/api/audit?limit=3` 200, `/metrics` 200. The dashboard proxied through
  it rendered the nodes, jobs panel, optional-plugin card, 25 metric series, and
  the FL state (no fabricated jobs/rounds). Live proxy: **51/51**; client
  fallback: **40/40** through the live proxy / **28/28** standalone; gateway
  tests include the new jobs/rounds endpoints; `scripts/gateway_e2e.sh` PASS
  (fail-closed 502/503 + Retry-After after worker loss). Headless screenshots:
  `gui/screenshots/dashboard-mock.png` and `dashboard-live.png`.

Open risks / cross-agent needs:

1. RESOLVED (v1.0.4): `GET /api/jobs` is implemented (admin-gated,
   audit-derived/completed-only, limit/cap); the live proxy/fixture suites pass
   51/51 and 40/40. The `/api/audit` admin-key requirement remains for direct
   audit clients; the dashboard uses `/api/jobs` where available.
2. RESOLVED (v1.0.4): `GET /api/federation/rounds/latest` is implemented and
   returns the coordinator status or an explicit `round:null` + reason; the FL
   panel no longer relies on a 404 fallback. Extending it to real rounds needs a
   coordinator listing/detail endpoint (out of scope).
3. STILL APPLICABLE: if `GATEWAY_ADMIN_KEY` is set, `/api/audit` requires
   `X-Admin-Key`; the dashboard shows a clear admin note in strict mode and
   uses `/api/jobs` where available.
4. Gateway static serving/proxying is a deployment choice; if not implemented,
   use `make gui-dev GATEWAY_URL=...` (the UI still works, with the same-origin
   limitation avoided by the proxy).
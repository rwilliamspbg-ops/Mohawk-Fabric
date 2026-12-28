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
| `GET /api/jobs` | API key | **not defined** | 404 → `/api/audit?limit=10` fallback, panel renamed **Recent requests** |
| `GET /api/federation/rounds/latest` | API key | **not defined** | 404 → FL panel shows state + "no active round detail" |
| `GET /api/audit?limit=n` | API key + `X-Admin-Key` when `GATEWAY_ADMIN_KEY` is set | exists (`{"entries":[...],"count":N}`) | fallback job list; no admin header is sent by the UI |

### 2.1 Recommended additions (small, additive)

```
GET /api/jobs
  Auth: API key (no admin key)
  200 {"count":3,
       "jobs":[
         {"job_id":"job_7f3a2c91","model_id":"llama-3.2-1b","node_id":"gpu-node-01",
          "status":"running","created_at":"2026-12-28T00:00:00Z",
          "started_at":"2026-12-28T00:00:05Z","tokens_per_second":42.5,"error":null}
       ]}
```

`status` should be one of `queued|running|loading|streaming|succeeded|failed`
(the UI treats the first five as active and filters the rest). The UI also
accepts `id`, `model`, `node`, and `updates_received`/`updates_expected` aliases.

```
GET /api/federation/rounds/latest
  Auth: API key
  200 {"round_id":"fl-beta-0007","status":"running","strategy":"fedavg",
       "base_model":"tests/fixtures/fl-tiny-llama/hf","dimension":64,"f":1,"m":3,
       "participants":[{"client_id":"client-a"},{"client_id":"client-b"}],
       "accepted":2,"expected":3,
       "created_at":"...","updated_at":"...",
       "digest":"sha256:...","error":null}
```

Equivalently, include a top-level `round` (or `coordinator_status.round`) in
`GET /api/federation/status`. The UI checks top level, `coordinator_status`, and
a `rounds` array, then falls back to `/api/federation/rounds/latest`.

Do not change existing routes or the bridge contract for this; additive endpoints
only. If `/api/jobs` is added, the audit fallback is unused but harmless.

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

## 6. Verification status (as of 2026-12-28)

- `python3 gui/smoke_test.py`: **PASS (10 checks)** — self-contained UI,
  public endpoints, auth (401 without/wrong, 200 with both headers), nodes,
  plugin, FL status + round 2/3, jobs, audit limit, 404.
- `make gui-build` and `make test-gui`: same checks via Makefile targets.
- Headless browser screenshot: `gui/screenshots/dashboard-mock.png` (when
  `--browser`/browser harness is available).
- Live Gateway run: against a real Gateway on :8002 with a test key and one
  registered node, `/health` 200, `/api/nodes` 200 (1 node), `/api/plugin/status`
  200 (`configured:false`, `required:false`), `/api/federation/status` 200
  (`enabled:false`, disabled), `/api/jobs` 404 (expected gap), `/api/audit?limit=3`
  200, `/metrics` 200. The dashboard proxied through it rendered the node, the
  **Recent requests** audit fallback, the optional-plugin card, 25 metric series,
  and the "Federation is not configured" FL state. Headless screenshots:
  `gui/screenshots/dashboard-mock.png` and `dashboard-live.png`.

Open risks / cross-agent needs:

1. Add `GET /api/jobs` (API key) or accept the audit fallback with admin-key
   handling; otherwise live "active jobs" is really "recent HTTP requests".
2. Add `GET /api/federation/rounds/latest` (or include the round in
   `/api/federation/status`); otherwise the FL panel shows enabled/state only.
3. If `GATEWAY_ADMIN_KEY` is set, `/api/audit` requires `X-Admin-Key`; add an
   admin-key field or rely on `/api/jobs`.
4. Gateway static serving/proxying is a deployment choice; if not implemented,
   use `make gui-dev GATEWAY_URL=...` (the UI still works, with the same-origin
   limitation avoided by the proxy).
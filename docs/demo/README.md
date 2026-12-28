# Mohawk Fabric demo walkthrough

A 45–60 second recorded walkthrough of **setup**, **run**, and **use** for a
local loopback demo. The README embeds the GIF; the MP4 is the full-quality
copy.

- `mohawk-demo.gif` — README embed, 800x500, 8 fps, 48-color palette,
  48.13 s, ~4.5 MB.
- `mohawk-demo.mp4` — 1440x900, 30 fps, H.264, 48.07 s, ~951 KB.
- `.capture/` — raw Playwright `.webm` files; scratch only, not committed.

The demo uses the deterministic `deploy/mock-worker/main.py` stub. It exercises
the Gateway's auth, registration, routing, readiness, and OpenAI-compatible
`/v1/chat/completions` surface. It does **not** run a real GGUF/llama.cpp
inference and does not bundle model weights. For real generation, register a
node pointing at an RPC-enabled llama.cpp worker or a real GGUF model.

## What is shown

1. **Setup** — `make gateway`; start the mock worker, control plane, and
   Gateway; check `/health` and `/v1/models`; register `mock-local`; start the
   operator dashboard proxy. The right side shows the live Gateway health, node
   health, and model list.
2. **Run** — full-screen live operator dashboard: Gateway operational, 1/1
   ready/healthy, `mock-local` on `ggml-rpc`, recent requests/audit.
3. **Use** — a real `POST /v1/chat/completions` through the Gateway, showing
   the request and the OpenAI-shaped JSON response (`mock-worker echo: …`,
   usage counts). The mock worker is a stub, not an inference engine.

## Prerequisites

- Node 18+ and npm (for Playwright/capture), plus `ffmpeg`/`ffprobe` for
  encoding.
- A running local stack on the demo ports: mock worker `18081`, control plane
  `18080`, Gateway `18000`, GUI proxy `18011`. See `transcript.txt` for the
  exact commands. The deck's iframe points at `http://127.0.0.1:18011/`.
- A Gateway API key of at least 16 characters (the Gateway's minimum). For the
  demo, run the Gateway in trusted loopback mode (no `GATEWAY_ADMIN_KEY`) so
  the GUI and `/demo/nodes` can read operator endpoints with the client key.
  Production should set `GATEWAY_ADMIN_KEY` and send it for operator writes.
- Playwright browsers: `npx playwright install chromium` (or use the cached
  browser in this environment).

## Regenerate

```sh
cd docs/demo
npm install
export DEMO_API_KEY='replace-with-a-demo-key'
export GATEWAY_API_KEY="$DEMO_API_KEY"

# Start the mock worker / control plane / Gateway / GUI proxy first, using the
# commands in transcript.txt. Then:
npm run record   # starts the deck server on :18020, records .capture/*.webm
npm run encode   # writes mohawk-demo.mp4 and mohawk-demo.gif
```

`record.js` starts and stops the static deck server itself. It waits for the
live setup card to report `live`, holds the setup view, opens the full-screen
dashboard, then sends a chat completion and waits for the `HTTP 200` response.
The final recording is 48.08 s at 1440x900/25 fps source; the MP4 is
1440x900/30 fps and the GIF is 800x500/8 fps.

`npm run serve` runs only the deck server (with `GATEWAY_API_KEY` and
`GATEWAY_URL` set) for manual browsing; `record.js` is the recorded path.

## Layout note

The deck is a static page under `docs/demo/`; `server.js` serves it and proxies
`/demo/health`, `/demo/models`, `/demo/nodes`, and `/demo/chat` to the Gateway.
The browser never receives the Gateway API key. The GUI iframe is a live
`http://127.0.0.1:18011/` dashboard; the recorder preloads the demo key in that
frame's `sessionStorage`. Do not expose the deck server or the mock Gateway to
a public network.
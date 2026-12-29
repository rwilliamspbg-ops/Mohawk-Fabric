# External dependencies: llama.cpp, ggml-rpc, and GGUF models

Mohawk Fabric core does **not** build, vendor, or bundle llama.cpp, a GGUF
file, or model weights. Inference workers are external processes/images. This
document covers how to obtain, pin, verify, and point at them, plus the mock
worker used by the packaging demo.

Rules that apply to every path below:

* No weights in the repo, image, tarball, or Helm/K8s manifests.
* No AGPL code in core. llama.cpp is MIT; a GGUF's license comes from the
  model producer and must be checked before redistribution.
* Pin versions (commit/tag/digest) and record them; do not use `latest` for a
  release.
* Remote workers require mTLS/auth per the security plan; localhost Unix
  sockets or loopback are the default for the demo.

---

## 1. What the core expects from a worker

The core orchestrates; the engine owns tensor bytes. Workers are
llama.cpp/ggml-rpc servers (or an OpenAI-compatible HTTP server for the
single-node path). Relevant surfaces:

* `GET /health` — liveness; treat as a probe, not an auth oracle.
* `GET /v1/models` — model catalog.
* `POST /v1/chat/completions` — OpenAI-compatible inference (the user-facing
  Gateway path).
* `ggml-rpc` — the RPC protocol used for tensor-split/planned execution when
  the fabric's engine drives multiple workers. The core repo does not implement
  the wire protocol; workers must expose it (or the documented HTTP equivalent)
  for split deployments.

The mock worker in `deploy/mock-worker/` implements the HTTP/OpenAI surfaces
only (`/health`, `/version`, `/v1/models`, `/v1/chat/completions`,
`/v1/completions`). It does **not** implement ggml-rpc and does **not** stream
(`stream=true` returns 400). It is a deterministic echo stub for plumbing
tests, not an inference engine.

Environment/naming: the control plane and Gateway are configured by their own
variables (see `docs/API.md`, published). Packaging does not invent worker
URL flags; the Gateway contract is documented there, so wire
`MF_WORKER_URL`-style settings to the worker service/URL in packaging. For
Compose, the mock worker is reachable as `mock-worker:9000` on the compose
network.

---

## 2. Option A — use a prebuilt llama.cpp server image (recommended for demos)

```sh
# Pin an immutable tag or digest; inspect before pulling.
export LLAMA_SERVER_IMAGE=ghcr.io/ggml-org/llama-server:<tag-or-digest>
docker pull "$LLAMA_SERVER_IMAGE"
docker run --rm "$LLAMA_SERVER_IMAGE" --help | head -40   # confirm flags for your build
```

Compose opt-in (see `docker-compose.external-workers.yml`):

```sh
export LLAMA_SERVER_IMAGE=ghcr.io/ggml-org/llama-server:<tag-or-digest>
docker compose -f docker-compose.yml -f docker-compose.external-workers.yml \
  --profile external-workers up
```

Notes:

* The override does not hardcode a tag because llama.cpp tags move; a wrong tag
  fails at pull with a clear error. Pin by digest for releases.
* Mount/download the GGUF yourself; the image is not a model distribution.
* Some images wrap the server with a different entrypoint/port. Verify with the
  image's `--help` and adjust `command`/`ports` in the override; do not assume
  `:8080` across all images.
* Healthchecks assume `/health` on the server port; adjust if your build
  exposes a different path.

---

## 3. Option B — build llama.cpp from source (RPC/split capable)

Use this when you need `ggml-rpc`/server features or a specific backend. Build
outside the repo; do not commit the build or models.

```sh
# Toolchain: cmake >= 3.18, a C/C++ compiler, and optionally BLAS/CUDA/Metal.
git clone https://github.com/ggml-org/llama.cpp.git
cd llama.cpp
git checkout <pinned-tag-or-commit>

cmake -B build \
  -DGGML_CURL=ON \
  -DGGML_RPC=ON \
  -DCMAKE_BUILD_TYPE=Release
# Add backend flags for your target, e.g. -DGGML_CUDA=ON, -DGGML_HIP=ON,
# -DGGML_VULKAN=ON, or -DGGML_METAL=ON (macOS). Keep the flag set minimal
# and documented for reproducibility.

cmake --build build --config Release --target llama-server -j"$(nproc)"
# The llama-server binary provides the HTTP/OpenAI API; ggml-rpc is the
# separate RPC server target in builds that enable it (verify with --help).
```

Build/output notes:

* The server binary path/name varies by build and platform (`build/bin/llama-server`
  or `build/llama-server`); locate it and record the path in your deployment doc.
* Enable only the backends you need; unused backends enlarge the image and
  attack surface.
* Record the llama.cpp commit, CMake flags, and host/backend in the deployment
  manifest. This is the counterpart to C's artifact manifest, which covers
  Mohawk Fabric artifacts only.
* llama.cpp is MIT; keep its license/NOTICE with the worker distribution.

Run a single worker:

```sh
./build/bin/llama-server -m /path/to/model.gguf --host 127.0.0.1 --port 8080
curl -fsS http://127.0.0.1:8080/health
curl -fsS http://127.0.0.1:8080/v1/models
```

For multi-node tensor split, follow the fabric's placement/contract docs and
the engine's RPC expectations; this packaging task does not implement or
claim split routing. The split/failover gates (`make two-node`, `make failover`)
use RPC-enabled builds and a GGUF, which are external prerequisites.

---

## 4. GGUF model acquisition and verification

Models are external artifacts. Obtain them from the producer (typically a
Hugging Face model repository) and verify before use.

```sh
# Example only: replace repo/file with the pinned model and quant.
# pip install huggingface_hub   (or use hf CLI)
hf download <repo> --include "<file>.gguf" --local-dir ./models
sha256sum ./models/<file>.gguf
# Compare against the producer's published checksum, if provided.
```

Guidance:

* Pin the repository, revision/commit, filename, quantization, and SHA-256.
  Record all five in the deployment manifest/release notes.
* Check the model's license and acceptable-use terms before redistribution;
  do not assume a permissive license because the inference runtime is MIT.
* Estimate disk space from the file size plus engine overhead; do not bundle
  weights in the repo or container images. If a runtime download is used,
  make it explicit, idempotent, checksummed, and opt-in.
* Do not commit GGUF/safetensors files; `.dockerignore` and `deploy/package.py`
  reject them in artifacts.
* Conversion (e.g. from HF weights to GGUF) is model-specific; document the
  converter/tool version and checksums if your deployment requires it. This
  repo does not ship converter logic or weights.

Smoke a worker before routing traffic:

```sh
curl -fsS http://127.0.0.1:8080/v1/models
curl -fsS http://127.0.0.1:8080/v1/chat/completions \
  -H 'Content-Type: application/json' \
  -d '{"model":"<model-or-alias>","messages":[{"role":"user","content":"ping"}],"max_tokens":16}'
```

Expect a completion id, choices[0].message.content, and usage counts. Do not
record throughput/latency numbers from a first warm-up run as benchmarks; use
the repo's benchmark docs and repeated, stated conditions if numbers are
needed.

---

## 5. Mock worker (demo, no weights)

`deploy/mock-worker/` is a Python stdlib OpenAI-shaped stub:

```sh
python3 deploy/mock-worker/main.py --port 9000
curl -fsS http://127.0.0.1:9000/health
curl -fsS http://127.0.0.1:9000/v1/models
curl -fsS http://127.0.0.1:9000/v1/chat/completions \
  -H 'Content-Type: application/json' \
  -d '{"model":"mock-local","messages":[{"role":"user","content":"hello"}]}'
```

It returns `mock-worker echo: <last user message>` with token counts derived
from length. It is for routing/auth/plumbing tests and Compose demos only. It
has no ggml-rpc, no streaming, no batching, no quantization, and no inference.
Its Dockerfile (`deploy/mock-worker/Dockerfile`) builds a non-root slim image
and is included in the deployment bundle.

---

## 6. Versions, upgrades, and rollback

* Pin llama.cpp/worker image, model revision, quant, and GGUF SHA-256 in the
  deployment manifest; record the Mohawk Fabric release version alongside.
* Upgrade one component at a time; re-run the worker smoke, then the fabric's
  two-node/failover/parity gates if routing or split behavior changed.
* Keep the previous image digest and model artifact for rollback; do not
  delete the prior release directory until the new one passes clean-room.
* If a worker update changes `/health` or the OpenAI response shape, treat it
  as a contract change and update `docs/API.md`/contract docs with the owner,
  not silently in packaging.

---

## 7. Licensing and supply chain

* llama.cpp: MIT (upstream license/NOTICE travels with the worker build).
* GGUF/model: license from the model producer; verify before distribution.
* Mohawk Fabric core: Apache-2.0. AF_XDP plugin: AGPL-3.0, separate,
  optional, never bundled or installed by these commands.
* SBOM/signing are Agent D's deliverables; this document covers runtime
  dependencies only (build SBOM/binary/image provenance is in §8). C's artifact
  manifest covers Mohawk Fabric build inputs and digests, not third-party
  model/worker licenses.

---

## 8. Toolchain pin and SBOM/binary/image provenance

### Toolchain

- The control-plane module requires Go 1.27.2 (`go 1.27.2` in
  `control-plane/go.mod`). CI pins the exact patch in `.github/workflows/ci.yml`
  and `.github/workflows/package.yml` (`actions/setup-go@v5`,
  `go-version: "1.27.2"`), and `.tool-versions` records `golang 1.27.2` for
  asdf/mise users.
- A host with older Go (e.g. 1.26.8) still builds via `GOTOOLCHAIN=auto` (the
  default), which downloads and uses the toolchain required by `go.mod`.
  Verified 2026-12-29: `cd control-plane && go build ./...` exits 0 and the
  built binary reports `go1.27.2` in `go version -m`. Do not lower the `go`
  directive to match an older host; pin/toolchain-download instead.
- Local verification: `make verify` runs `go vet`/`go test ./...`,
  `cargo fmt`/`clippy`/`test`, the contract validator, the license gate, and
  the Helm Gateway check (exit 0 on the 1.27.2 toolchain).

### SBOM coverage and commands

- Dependency inventory (existing, `make sbom` / `make sbom-check`,
  `scripts/sbom.py all`): Go module graph from `go version -m` and Rust crates
  from `cargo metadata --locked` (Cargo.lock fallback), CycloneDX 1.6.
- Built-binary provenance (`scripts/sbom.py binary`):
  `python3 scripts/sbom.py binary --out build/sbom/binary.cdx.json --version "$(cat VERSION)"`
  builds the `control-plane` root (`mohawk-control-plane`) and `./cmd/gateway`
  (`mohawk-gateway`) with `-trimpath`, and records SHA-256/SHA-512, embedded Go
  version, build flags, and VCS revision/modified (`go version -m`).
  Override with `--binary NAME:PACKAGE` (repeatable); defaults are the two
  binaries above. Component version is the `--version` passed (release version);
  local `go build` uses in-tree version constants (1.0.2/1.0.0) while
  Docker/packaging stamp `VERSION` (1.0.3), so use the image SBOM for shipped
  binaries.
- Image SBOM (`scripts/sbom.py image`):
  `python3 scripts/sbom.py image --image mohawk-fabric-control-plane:$(cat VERSION) --out build/sbom/image.cdx.json --version "$(cat VERSION)"`
  runs pinned syft 1.19.0 (linux/amd64 binary sha256
  8a7afb8d83accb7c07fe80e3b716ed12e820be0aaf7fbc8f21dd3e61683ab5db, tarball
  sha256 1dec148ea36aef68a866e35528974b5dbc106ba0b545f1a262ad977d48294637;
  auto-installed to `build/tools/` when not on PATH) and adds an image component
  (`pkg:oci/...`, `mohawk:imageRef`/`mohawk:imageDigest`) plus SHA-256/512 for
  the two in-image binaries. If syft cannot reach the Docker daemon (rootless or
  remote), it falls back to `docker save` + a `docker-archive:` scan. Requires
  the image locally (`make docker-build VERSION=$(cat VERSION)`).
- Coverage delta: before this change the SBOMs were dependency inventory only
  (3 files / 1,043 components in the rc.1 build). `build/sbom/` can now hold
  five files: the two dependency inventories, the merged core SBOM,
  `binary.cdx.json` (root + 2 binaries), and `image.cdx.json` (syft packages
  and binaries + image identity). `make sbom-check` /
  `scripts/sbom.py check --dir build/sbom` validates every `*.cdx.json`
  (CycloneDX 1.6 structure, unique refs, purl schemes, required prefixes, image
  digest property); the generate commands validate before exiting 0.
- SBOMs are inventories, not vulnerability guarantees. The dependency
  vulnerability scan remains Agent-Security's grype job; this wave adds no grype
  or scan step and does not merge the AGPL plugin into a core SBOM.
- Image builds use floating `golang:1.27-bookworm` (1.27.5 when the v1.0.3 image
  was built) while CI pins 1.27.2, so in-image binary hashes differ from
  CI-built 1.27.2 binaries; pinning the Dockerfile base image (outside this
  wave's file scope) is needed for byte-level parity.

---

## 9. Troubleshooting

| Symptom | Likely cause / fix |
| --- | --- |
| `connection refused` on worker port | Server not running, bound to 127.0.0.1 only, or wrong port; check `--host/--port` and firewall |
| `/v1/models` 404 | Build/image exposes a different path or is not the server; check `--help`/image entrypoint |
| Model not found at load | Wrong path/alias, missing GGUF, or permissions; pass an absolute path and check logs |
| OOM/kill at load | Model size + context/K/V too large for RAM; reduce context/quant or add RAM |
| ggml-rpc errors for split | RPC not enabled in the build, wrong endpoint, or tensor/backend mismatch; verify with the engine's expectations and a single-worker baseline |
| Container pull fails for the tag | Tag moved/does not exist; pin a digest or an existing tag |
| Mock worker returns 400 on streaming | Expected: the stub does not implement `stream=true`; use a real server for streaming |

---

## 10. What this document does not claim

* It does not claim the core implements ggml-rpc, tensor split, or routing.
* It does not provide model weights, download automation for specific models,
  or benchmarks.
* It does not cover remote/multi-site deployment security; that follows the
  security plan (mTLS, pinned identity) and is not enabled by default.
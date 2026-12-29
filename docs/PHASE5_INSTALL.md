# Phase 5 — Installation, Packaging, and Clean-Room Procedure

Version: **1.0.2** (see `VERSION`). Core license: **Apache-2.0**.
The optional AF_XDP plugin is **AGPL-3.0**, a separate repository/process, and is
never installed, bundled, or required by this document. No model weights are
downloaded or bundled by any command here.

This document is the operator and release engineer's path from a clean machine to
a running control plane, plus the exact clean-room procedure that was executed
on 2026-12-29 on a host with Docker 29.10.2 (no podman), Go 1.26.8, and Rust
1.96.0. Commands are copy-pasteable. All paths below are relative to the repo
root unless stated otherwise.

---

## 1. Scope and prerequisites

| Item | Requirement |
| --- | --- |
| OS | Linux (x86_64 or aarch64). macOS/Windows are documented but not supported by `install.sh` |
| CPU | Any x86_64/ARM64 CPU; the control plane is a single Go process |
| Toolchain (source build) | Go 1.27.2 (module `go 1.27.2`); optional Rust 1.82+ for `--rust` |
| Toolchain (tarball install) | None: POSIX `sh`, `tar`, `sha256sum`, `curl` optional |
| Docker | Optional for the image path; Docker 29.10.2 verified here |
| Kubernetes | Optional; `kubectl` client for dry-run, a cluster for a real deploy |
| Helm | Optional for the chart; `helm template`/`helm lint` |
| Model weights | **Not required, not bundled, not downloaded by packaging** |
| AGPL plugin | **Not required, not bundled**; install separately from its own repository if wanted |

`install.sh` refuses author-local paths: it scans itself, the Dockerfile, and
`deploy/package.py` for `/home/ryan`, `~/Ghostlink`, and `/tmp/flvenv312` and
exits non-zero if any appears. This is a regression guard, not a claim about
other machines.

---

## 2. One-command bootstrap

### 2.1 From a release tarball (no toolchain)

```sh
VERSION=1.0.2
tarball="mohawk-control-plane_${VERSION}_linux_amd64.tar.gz"
sha256sum -c SHA256SUMS            # from the release directory
./install.sh --tarball "$tarball" --prefix "$HOME/.local/bin"
export PATH="$HOME/.local/bin:$PATH"
CONTROL_PLANE_ADDR=127.0.0.1:8080 mohawk-control-plane
curl -fsS http://127.0.0.1:8080/health     # 200; body includes "status":"ok"
                                              # (may also include service/time/version fields)
curl -fsS http://127.0.0.1:8080/version    # name/version/contract_version
```

`install.sh --tarball` verifies `<tarball>.sha256` when present, extracts
`bin/mohawk-control-plane` and `bin/mohawk-gateway`, installs both mode 0755,
and copies `VERSION`/`LICENSE`/`NOTICE`/`THIRD_PARTY_NOTICES.md` to
`$PREFIX/share/mohawk-fabric-$VERSION/`. Add `--systemd` (root only) to install
a hardened control-plane unit; omit it for a foreground process.

Run the Gateway (needs `GATEWAY_API_KEYS`, >= 16 characters):

```sh
GATEWAY_API_KEYS=test-key-0123456789abcdef \
  GATEWAY_CONTROL_PLANE_URL=http://127.0.0.1:8080 mohawk-gateway
curl -fsS http://127.0.0.1:8000/health
curl -fsS -H "X-API-Key: test-key-0123456789abcdef" http://127.0.0.1:8000/v1/models
```

Register the mock worker/model (or your real workers) with `POST /api/nodes`
and `POST /api/models` using the same key plus `X-Admin-Key`; see
`deploy/gateway_smoke.py` for a complete example.

### 2.2 From source (one command)

```sh
./install.sh                 # builds the control plane and Gateway with Go, installs both
./install.sh --rust          # also builds the Rust workspace (slow, no install)
./install.sh --prefix /opt/mf --systemd
```

Requires `go` in PATH and, for `--rust`, `cargo`. If a tool is missing the
script says which one and exits non-zero; it does not download toolchains.
Builds use `CGO_ENABLED=0`, `-trimpath`, and `-buildvcs=false`.

`install.sh --check` prints versions, arch, user, prefix, and tool presence
without changing anything, and exits non-zero on forbidden paths.

### 2.3 Docker / Compose

```sh
docker build -t mohawk-fabric-control-plane:1.0.2 .
docker run --rm -p 127.0.0.1:8080:8080 mohawk-fabric-control-plane:1.0.2
curl -fsS http://127.0.0.1:8080/health
curl -fsS http://127.0.0.1:8080/version
```

Compose demo (control plane + deterministic mock worker, no weights):

```sh
docker compose up --build          # adds the mock-worker profile
curl -fsS http://127.0.0.1:8080/health
```

Compose with the Gateway edge (control plane + mock worker + Gateway on
:8000, with the mock worker registered automatically):

```sh
export GATEWAY_API_KEYS=test-key-0123456789abcdef      # >= 16 chars
export GATEWAY_ADMIN_KEY=test-admin-0123456789abcdef
docker compose --profile demo --profile edge up --build
curl -fsS -H "X-API-Key: $GATEWAY_API_KEYS" http://127.0.0.1:8000/v1/models
curl -fsS -H "X-API-Key: $GATEWAY_API_KEYS" -H 'Content-Type: application/json' \
  -d '{"model":"mock-local","messages":[{"role":"user","content":"hello"}],"max_tokens":16}' \
  http://127.0.0.1:8000/v1/chat/completions
```

The `gateway` service runs the same image with `MF_SERVICE=gateway` and points
at the control plane; `register-worker` is a one-shot that registers the mock
worker (`http://mock-worker:9000`) and the `mock-local` model. The image
contains both binaries, so one build serves the control plane and the Gateway;
`docker run -e MF_SERVICE=gateway -p 8000:8000 ...` does the same outside
Compose. GATEWAY_API_KEYS must be a single key for this demo (the one-shot
reuses the same value).

Real workers are external. The opt-in override requires a pinned image:

```sh
export LLAMA_SERVER_IMAGE=ghcr.io/ggml-org/llama-server:<pinned-tag-or-digest>
docker compose -f docker-compose.yml -f docker-compose.external-workers.yml \
  --profile external-workers up
```

The image tag is intentionally not hardcoded: llama.cpp release tags move, and
a wrong tag should fail loudly at pull time rather than silently run an
unreviewed build. Pin an immutable tag or digest and record it in release
notes (see `docs/PACKAGING_DEPENDENCIES.md`).

The image contains both `mohawk-control-plane` (:8080) and
`mohawk-gateway` (:8000); `MF_SERVICE` selects the binary (default
control-plane). The Gateway needs `GATEWAY_API_KEYS` (>= 16 characters) and
optionally `GATEWAY_ADMIN_KEY`, plus `GATEWAY_CONTROL_PLANE_URL` for the
default set. The entrypoint exits with a clear error if `MF_SERVICE=gateway`
and the binary was not built. The image contains no weights, no plugin code,
and no author-local paths (`.dockerignore` enforces this at build context
time).

---

## 3. Kubernetes / Helm multi-node demo

### 3.1 Plain manifests

```sh
kubectl apply -f deploy/k8s/                 # namespace, config, CP, 3 workers, services
kubectl -n mohawk-fabric get pods,services
kubectl -n mohawk-fabric port-forward svc/mohawk-control-plane 8080:8080
curl -fsS http://127.0.0.1:8080/health
```

Images are `mohawk-fabric-control-plane:1.0.2` and
`mohawk-fabric-mock-worker:1.0.2`. Load/retag them for the cluster first
(`kind load docker-image`, `minikube cache add`, or your registry). The worker
Deployment spreads 3 replicas across nodes with `ScheduleAnyway`, so single-node
clusters still schedule. The mock worker is a deterministic OpenAI-shaped stub,
not an inference engine, and carries no weights.

Optional Gateway (not in the default set; apply after the default manifests):

```sh
docker build -t mohawk-fabric-control-plane:1.0.2 .   # contains both binaries
kubectl apply -f deploy/k8s/optional/
```

`deploy/k8s/optional/` contains:

* `60-deployment-gateway.yaml` — Gateway Deployment from the core image with
  `MF_SERVICE=gateway`, keys from `mohawk-gateway-secrets`, and
  `GATEWAY_CONTROL_PLANE_URL=http://mohawk-control-plane:8080`; readiness uses
  `/ready` (all workers reachable) and liveness `/health`.
* `65-secret.yaml` — placeholder API/admin keys (replace before use; both must
  be >= 16 characters). Use a SealedSecret/ExternalSecret in real clusters.
* `70-register-worker.yaml` — one-shot Job that registers `mock-local` against
  the `mohawk-workers` service and the matching model, so the Gateway has
  something to route to.

The default set excludes the Gateway. The mock workers are the deterministic
stub from `40-deployment-workers.yaml` (external in real deployments, no
weights). The Helm chart includes the Gateway when `gateway.enabled=true`
(see 3.2); the optional plain manifests above also cover it.

### 3.2 Helm

```sh
helm lint deploy/helm/mohawk-fabric
helm template mohawk deploy/helm/mohawk-fabric --namespace mohawk-fabric
helm upgrade --install mohawk deploy/helm/mohawk-fabric \
  --namespace mohawk-fabric --create-namespace \
  --set controlPlane.image.tag=1.0.2 \
  --set workers.image.repository=<your-worker-repo> --set workers.image.tag=<pinned>
```

To include the Gateway and registration Job, add `--set gateway.enabled=true`
(after replacing the placeholder keys or using an ExternalSecret/SealedSecret);
`helm template ... --set gateway.enabled=true` renders the Gateway, Secret, and
Job for inspection. The optional plain manifests under `deploy/k8s/optional/`
remain an alternative.

Defaults: 1 control plane, 3 workers, `gateway.enabled=false`. With
`gateway.enabled=true` the chart also renders the Gateway (:8000, core image
with MF_SERVICE=gateway), a placeholder secret (replace before use or use an
ExternalSecret/SealedSecret), and a one-shot registration Job that registers
the mock worker. Resource requests/limits set, non-root and read-only root
filesystems, topology spread across hostnames.

---

## 4. Versioned binaries and release layout

`make package` builds both architectures, stamps the version, smoke-tests each
native binary, and writes:

```
release/1.0.2/
  mohawk-control-plane_1.0.2_linux_amd64.tar.gz
  mohawk-control-plane_1.0.2_linux_arm64.tar.gz
  mohawk-fabric-deployment-1.0.2.tar.gz
  SHA256SUMS
  packaging-manifest.json
  LICENSE  NOTICE  THIRD_PARTY_NOTICES.md  VERSION
```

Each control-plane tarball contains `bin/mohawk-control-plane`,
`bin/mohawk-gateway`, `VERSION`, and the three license files. The deployment
bundle contains `install.sh`, `Dockerfile`, compose files, `deploy/**` (K8s +
Helm, including `deploy/gateway_smoke.py` and the mock worker), and the three
packaging docs. Checksums are SHA-256; `SHA256SUMS` uses bare filenames so
`sha256sum -c SHA256SUMS` works inside the release directory, and
`packaging-manifest.json` keeps repo-relative paths plus build metadata
(commit, dirty flag, Go version, per-artifact digest, smoke results, license
boundaries, exclusions).

`deploy/package.py check` re-verifies every digest and tarball contents (no
`.gguf`/`.safetensors`/weight `.bin`, no author-local paths), the LICENSE
text, and for the native tarball starts the tarball's control plane, mock
worker, and Gateway on loopback and runs the full path: `/health`, `/version`,
`/v1/models` auth (401 without a key), worker/model registration,
`/v1/models`, and `/v1/chat/completions` through the Gateway. Cross-arch
binaries (both components) are checked by ELF `e_machine` rather than
execution. The manifest records a `components` section with each binary and
its smoke status.

`release/` is build output: it is not committed and CI uploads it as an
artifact (`package.yml`). Keep the directory for the signing handoff to D and
for local verification; regenerate with `make package` after any packaging or
installer change.

**Signing is not performed here.** C produces artifacts and checksums; D owns
signing and SBOM. Handoff to D: the release directory above plus
`packaging-manifest.json`; D signs the tarballs and records provenance. A
dry-run signing command is documented in `docs/PHASE5_INSTALL.md` §9 and is not
executed by C.

Version stamping: `deploy/package.py build` uses a Go overlay to replace only
the `controlPlaneVersion` constant in a temporary copy of
`control-plane/main.go` and the `Version` constant in
`control-plane/internal/gateway/types.go` (the repository source is
untouched). `deploy/docker/stamp-version.sh` does the same for the Docker build
(`--gateway` for the Gateway constant). If either constant is renamed or
missing, both fail loudly rather than shipping a mislabeled binary.

---

## 5. Phase 5 clean-room procedure

Goal: prove the release and the source build work on a clean tree with a
minimal environment, without author-local paths, toolchains-in-place, model
weights, or AGPL plugin code.

`deploy/cleanroom.py` executes the following and writes
`deploy/evidence/clean-room.log`. Run it with:

```sh
make cleanroom
# or:
python3 deploy/cleanroom.py --log deploy/evidence/clean-room.log
```

Step by step (mirrors the script; each step is also visible in the log):

1. **Snapshot.** The working tree (the release source) is copied to a temporary
   directory excluding `.git`, `target/`, `build/`, `release/`,
   `control-plane/tmp`, `deploy/evidence`, `__pycache__`, `*.pyc`, `*.log`,
   `*.gguf`, and `*.safetensors`. Because the release is built from the working
   tree, the clean-room source matches it; build outputs, logs, fixtures, and
   weights are not carried in.
2. **Release build (if absent).** `python3 deploy/package.py build --source
   <snapshot> --out <tmp>/release` produces amd64/arm64 tarballs, the deployment
   bundle, `SHA256SUMS`, and the manifest.
3. **In-container clean build/install.** A `golang:1.27-bookworm` container
   mounts the snapshot and runs:
   `docker exec <c> env -i PATH=/usr/local/go/bin:/usr/bin:/bin HOME=/tmp sh -c './install.sh --build --prefix /opt/mf'`
   then starts the installed binary with `env -i` and curls `/health` and
   `/version`, asserting `version == 1.0.2`.
4. **Tarball clean-room install.** On the host (or any minimal env):
   `env -i PATH=/usr/bin:/bin HOME=<tmp> ./install.sh --tarball
   release/1.0.2/mohawk-control-plane_1.0.2_linux_amd64.tar.gz --prefix <tmp>/opt/bin`
   then run it with `env -i` and curl both endpoints, asserting the stamped
   version. The tarball also contains `bin/mohawk-gateway`; install it with
   the same `--tarball` invocation and smoke the full path with the mock
   worker:

   ```sh
   python3 deploy/gateway_smoke.py --bin-dir <prefix> --expect-version 1.0.2 \
     --mock-worker deploy/mock-worker/main.py
   ```

   It starts the installed control plane + mock worker + Gateway and asserts
   `/health`, `/version`, `/v1/models` 401-without-key, worker/model
   registration, `/v1/models`, `/ready`, and `/v1/chat/completions` returning
   the fake-worker completion. No Go/Rust is used in this path.
5. **Docker build + smoke.** `python3 deploy/docker_smoke.py --context
   <snapshot> --version 1.0.2` builds the image, runs the control plane, mock
   worker, and Gateway containers on a private network, and asserts control
   plane `/health`/`/version`, Gateway `/health`/`/version`, `/v1/models`
   401-without-key, worker/model registration, `/ready`, `/v1/models`, a
   `/v1/chat/completions` fake-worker completion, and non-root users. The
   container healthcheck reaches `healthy`.
6. **Kubernetes/Helm validation.** `kubectl apply --dry-run=client -f
   deploy/k8s/` and `-f deploy/k8s/optional/` (including the Gateway
   Deployment, Secret, and registration Job); `helm template
   mohawk deploy/helm/mohawk-fabric --namespace mohawk-fabric` when Helm is
   installed. Missing tools are reported as `SKIP`, not `PASS`.
7. **Release check.** `python3 deploy/package.py check --release
   release/1.0.2`: digests, tarball layout (both binaries), absence of
   weights/author-local paths, LICENSE text, the full control plane + Gateway
   + mock worker smoke from the native tarball, and ELF `e_machine` checks for
   both components on the other architecture.
8. **Tree scans.** Every snapshot, installed prefix, and artifact is scanned for
   `/home/ryan`, `Ghostlink`, `flvenv312` and for `.gguf`/`.safetensors`/weight
   `.bin` files.

Pass criteria: zero `FAIL` lines; `SKIP` lines are acceptable only when the
tool is genuinely absent and are listed in the summary. The recorded run on
2026-12-29 (Docker, Helm, and kubectl available) is summarized in §6; re-run
`make cleanroom` for the current machine's result.

### Manual reproduction (without the script)

```sh
tmp=$(mktemp -d)
mkdir -p "$tmp/repo"
tar -C /path/to/Mohawk-Fabric --exclude=.git --exclude=target --exclude=build \
  --exclude=release --exclude=control-plane/tmp --exclude=deploy/evidence \
  --exclude=__pycache__ --exclude='*.pyc' --exclude='*.log' --exclude='*.gguf' \
  --exclude='*.safetensors' -cf - . | tar -C "$tmp/repo" -xf -
cd "$tmp/repo"
docker run --rm -v "$PWD":/src -w /src golang:1.27-bookworm \
  sh -c 'env -i PATH=/usr/local/go/bin:/usr/bin:/bin HOME=/tmp ./install.sh --build --prefix /opt/mf/bin'
docker run --rm -v "$PWD":/src -w /src golang:1.27-bookworm sh -c '
  CONTROL_PLANE_ADDR=127.0.0.1:8080 /opt/mf/bin/mohawk-control-plane >/tmp/cp.log 2>&1 &
  sleep 2; curl -fsS http://127.0.0.1:8080/health; echo
  curl -fsS http://127.0.0.1:8080/version; echo'
python3 deploy/gateway_smoke.py --bin-dir /opt/mf/bin --expect-version 1.0.2 \
  --mock-worker deploy/mock-worker/main.py
```

(`install.sh --prefix` installs the binary as `<prefix>/mohawk-control-plane`;
the snippet uses `/opt/mf/bin` so the binary path is `/opt/mf/bin/mohawk-control-plane`.)

---

## 6. Recorded clean-room result (2026-12-29)

<!-- CLEAN_ROOM_RESULT: recorded from the 2026-12-29 run; regenerate with
     `make cleanroom` and update this summary if the procedure changes. -->

Recorded 2026-12-29: `make cleanroom` finished with **0 failures** (0 SKIP) on
a host with Docker 29.10.2, kubectl v1.32.0, and Helm v3.16.3 installed, using
the 1.0.2 release artifacts. Full transcript:
`deploy/evidence/clean-room.log`.

Coverage in that run:

* clean source snapshot (working tree with build outputs, logs, fixtures,
  and weights excluded, no `target/` or `deploy/evidence`) with no
  author-local paths or weights in the packaging surface;
* in-container clean build/install in `golang:1.27-bookworm` with `env -i`
  and a system PATH, then `/health` and `/version` from the installed binary
  (version stamped to 1.0.2);
* release tarball install with `env -i`, no toolchain, into a nested
  non-existent prefix, then `/health` and `/version` (1.0.2) for the control
  plane and a full Gateway smoke from the installed binaries
  (`/health`, `/version`, `/v1/models` 401-without-key, worker/model
  registration, `/ready`, `/v1/models`, and `/v1/chat/completions` returning
  the fake-worker completion);
* Docker image build + container smoke: control plane and Gateway
  `/health`/`/version` (1.0.2), `contract_version` 1.0.0, `/v1/models` 401
  without a key, mock worker + model registration, `/ready`, `/v1/models`, a
  `/v1/chat/completions` fake-worker completion, healthcheck `healthy`, and
  non-root users;
* `kubectl apply --dry-run=client` for `deploy/k8s/` and
  `deploy/k8s/optional/` (Gateway Deployment, Secret, registration Job);
  `helm template` rendered the default 2 Deployments/2 Services (1 control
  plane, 3 workers) and, with `gateway.enabled=true`, 3 Deployments/3 Services
  plus 1 Secret and 1 registration Job;
* `deploy/package.py check`: checksums, tarball layout with both binaries, no
  weights/author-local paths, the full control plane + Gateway + mock worker
  smoke from the native tarball, and arm64 ELF `e_machine` checks for both
  components.

Reproduce with `make cleanroom` (or `make cleanroom-quick` without Docker).
Missing tools are reported as `SKIP`, never `PASS`.

Log note: `deploy/gateway_smoke.py` prints a hardcoded `gateway /version 1.0.0`
label in two PASS lines while its assertion uses `--expect-version 1.0.2`; the
JSON detail in `deploy/evidence/clean-room.log:93` (2026-12-29 run) shows
`"version": "1.0.2"`. This is a cosmetic log-label bug, not a version mismatch.

---

## 7. Verification matrix and commands

| Check | Command | Expected |
| --- | --- | --- |
| Repo gates | `make verify` | exit 0 (lint, Go/Rust tests, contract, license) |
| Build binaries | `make package` | 3 artifacts, manifest, checksums |
| Release integrity | `make package-check` | exit 0, amd64 smoke + arm64 ELF check |
| Gateway smoke | `make gateway-smoke` | full control plane + mock worker + Gateway path, chat completion |
| Container build/smoke | `make docker-smoke` | CP + Gateway `/health`/`version`, 401, registration, `/ready`, models, chat, non-root |
| Clean room | `make cleanroom` | zero FAIL; skips listed |
| K8s manifests | `kubectl apply --dry-run=client -f deploy/k8s/` | all accepted |
| Helm render | `helm template mohawk deploy/helm/mohawk-fabric` | valid manifests |
| Installer guard | `./install.sh --check` | no forbidden paths, prints toolchain status |

`make verify` is the repository gate and does not build Docker images; packaging
checks are separate and additive.

---

## 8. Uninstall

```sh
./install.sh --uninstall --prefix "$HOME/.local/bin"
# systemd:
sudo systemctl disable --now mohawk-control-plane
sudo rm -f /etc/systemd/system/mohawk-control-plane.service
sudo systemctl daemon-reload
```

Containers: `docker compose down` (add `--volumes` only if you intentionally
want to delete named data; the default demo has none). Kubernetes:
`kubectl delete ns mohawk-fabric`.

---

## 9. Signing handoff to Agent D (not executed by C)

C produces unsigned artifacts and checksums. D signs. A dry-run shape (D's
tooling, D's secrets; not run here):

```sh
# after D provides cosign/sigstore and a signing identity
cd release/1.0.2
cosign sign-blob --yes \
  --bundle mohawk-control-plane_1.0.2_linux_amd64.tar.gz.sigstore.json \
  mohawk-control-plane_1.0.2_linux_amd64.tar.gz
cosign verify-blob --bundle ... --certificate-identity ... --certificate-oidc-issuer ... \
  mohawk-control-plane_1.0.2_linux_amd64.tar.gz
```

C must not hold or commit signing keys, and must not add a `sign-release` target
that can sign without D's dry-run path. SBOM generation is D's
(`make sbom`); C's manifest records artifact digests only.

---

## 10. External dependencies and limits

* **llama.cpp/GGUF workers** are external: see `docs/PACKAGING_DEPENDENCIES.md`.
  The core does not build or bundle llama.cpp, a GGUF, or a model.
* **Gateway (:8000)** is implemented by Agent A; packaging ships the built
  `mohawk-gateway` binary in the tarballs, the image (`MF_SERVICE=gateway`),
  the Compose edge profile with registration, and the optional K8s Gateway
  Deployment/Secret/Job. No weights or plugin code are included with it.
* **AF_XDP plugin** is AGPL-3.0, separate, optional, and not installed by any
  command here. `--with-afxd` is not implemented in this installer; the plugin
  must be installed from its own release with its own notices.
* **macOS/Windows**: `install.sh` targets Linux. On macOS, build the Go binary
  natively (Go supports it) but the systemd/K8s/Docker Compose assumptions are
  Linux-oriented; Windows requires WSL2 or Docker Desktop with the Linux
  workflow, which is not tested here and is not claimed as supported.

---

## 11. Troubleshooting

| Symptom | Cause / fix |
| --- | --- |
| `go toolchain not found` | Install Go 1.27+ or use `--tarball`/`--release-url` |
|| `controlPlaneVersion not found` / `Version const not found` | Agent A renamed a constant; update `deploy/package.py` (`patch_const` needles) and `deploy/docker/stamp-version.sh` together |
| Gateway `/v1/models` 401 | Missing/short `GATEWAY_API_KEYS` or the key is not the one used in the request; keys must be >= 16 characters |
| Gateway `/ready` 503 / chat 503 | No registered worker or the worker URL is unreachable from the Gateway; register with `POST /api/nodes` and check `/ready` |
| Registration 401 `admin_unauthorized` | `GATEWAY_ADMIN_KEY` is set but `X-Admin-Key` is missing/wrong, or trusted mode is expected; send both headers or unset the admin key |
| Docker build fails at `go build` | The working tree has in-flight edits; build from a clean tag/snapshot (`git archive`) or wait for the owner |
| `/version` shows 0.1.0 in Docker | The image was built without `--build-arg MF_VERSION`; pass the release version or rebuild |
| Healthcheck stuck `starting` | First probe interval is 10s with a 5s start period; wait one cycle |
| `env -i` install fails | `tar`/`sha256sum` missing from the minimal PATH; add them |
| K8s `ImagePullBackOff` | Images not loaded/pushed; see `deploy/k8s/README.md` |
| Helm render errors | Chart version/values mismatch; run `helm lint` first |

---

## 12. Open risks

* Agent A owns the production control plane/Gateway. Packaging asserts the
  endpoints and the full Gateway path with the mock worker (health, version,
  auth, registration, `/v1/models`, chat completion), but not real llama.cpp
  inference, tensor-split placement, or multi-node behavior. Real inference
  through the Gateway is covered separately by `make gateway-e2e-real` with a
  GGUF and a bridge adapter; tensor-split placement/multi-node behavior remains
  outside packaging.
* Cross-arm binaries (both the control plane and the Gateway) are ELF-checked
  and executed under qemu-user via `make test-arm64-qemu` (`/health` 200,
  `/ready` 200, full chat completion); rerun 2026-12-29 with the v1.0.3 signed
  tarball (`ARM64_TARBALL=release/1.0.3-signed/…arm64.tar.gz`) and exit 0,
  using qemu-aarch64-static 8.2.2 from the Ubuntu `qemu-user-static` .deb
  extracted without installing (`qemu-user-static` has no candidate in resolute).
  The script still defaults to the v1.0.0 tarball. Native arm64 hardware is
  not run.
* The mock worker is a stub; it is not evidence of inference throughput,
  latency, or multi-node split behavior. Those gates are `make two-node`,
  `make failover`, and `make parity` with real RPC workers.
* The clean-room snapshot copies the working tree (excluding build outputs,
  logs, fixtures, and weights), so uncommitted packaging changes are included;
  for a signed release, build from a clean commit and record the commit/dirty
  flag in the manifest.
* The optional K8s Gateway set uses placeholder keys and the mock workers; a
  real deployment needs real worker registration, secret management, and its
  own Gateway configuration (see `docs/PACKAGING_DEPENDENCIES.md`).
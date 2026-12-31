PY ?= python3
CARGO ?= cargo
GO ?= go
FL_REAL_PYTHON ?= $(if $(wildcard .venv-fl/bin/python),.venv-fl/bin/python,$(if $(wildcard /tmp/flvenv312/bin/python),/tmp/flvenv312/bin/python,))
FL_REAL_LLAMA_SRC ?= /home/ryan/.local/llama/src
FL_LLAMA_COMMIT ?= 7f6ead1

.PHONY: verify test build lint contract licenses fmt clean two-node failover authz parity phase2 fl-beta fl-beta-real fl-real-env fl-llama-build fl-real-env-check fl-beta-full helm-gateway-check fed-eval-fast fed-eval-dp-fast fed-eval-p2 fed-eval-p3-fast fed-eval-p3 wan-bft-smoke wan-bft-full

verify: lint test contract licenses helm-gateway-check

test:
	cd control-plane && $(GO) test ./...
	$(CARGO) test --workspace

# Fast CPU gates for the toy fed_eval harness (Phase 0/1/2 fast). Requires torch+pytest;
# does not run the full 63-run matrix, the DP 6-round utility, or any GPU/WAN job.
fed-eval-dp-fast:
	cd experiments/fed_eval && $(PY) -m pytest -q tests/test_dp_sgd_phase2.py -m "not slow"

fed-eval-fast: fed-eval-dp-fast
	cd experiments/fed_eval && $(PY) -m pytest -q \
		tests/test_secure_agg.py \
		tests/test_secure_agg_same_state_exact.py \
		tests/test_secure_agg_deterministic.py \
		tests/test_p0_security_wiring.py \
		tests/test_secagg_native.py
	cd experiments/fed_eval && $(PY) measure_secure_residual.py

# Phase 1: native secure-aggregation tests are included above; this target also
# regenerates the toy-vs-native benchmark artifact (CPU, tiny config, ~30s).
# Requires `cryptography` for native_secagg (pip install cryptography).
fed-eval-p1: fed-eval-fast
	cd experiments/fed_eval && $(PY) bench_secagg_modes.py

# Phase 2 DP slow/utility + benchmark (not part of the fast gate).
fed-eval-p2: fed-eval-fast
	cd experiments/fed_eval && $(PY) -m pytest -q tests/test_dp_sgd_phase2.py -m slow
	cd experiments/fed_eval && $(PY) bench_dp_modes.py --outdir results_p2_dp_sgd

# Phase 3 fast: Byzantine/Sybil unit tests + a 12-config runner smoke + plot.
# Does not run the full 1,440-run matrix.
fed-eval-p3-fast:
	cd experiments/fed_eval && $(PY) -m pytest -q tests/test_byz_matrix_p3.py
	cd experiments/fed_eval && $(PY) run_byz_matrix.py --preset smoke --max-configs 12 --outdir /tmp/fed_eval_p3_smoke --parallel 4 --quiet
	cd experiments/fed_eval && $(PY) plot_byz_matrix.py --summary /tmp/fed_eval_p3_smoke/summary.csv --outdir /tmp/fed_eval_p3_smoke/plots

# Phase 3 slow/full: 1,440-run matrix (2 n x 3 f x 2 Sybil x 4 aggregators x 6 attacks x 5 seeds),
# then plots. Local CPU ~6 min with 12 workers; CI slow job uses 4. Not part of the fast gate.
fed-eval-p3: fed-eval-p3-fast
	cd experiments/fed_eval && $(PY) run_byz_matrix.py --preset full --outdir results_p3_byz --parallel 12
	cd experiments/fed_eval && $(PY) plot_byz_matrix.py --summary results_p3_byz/summary.csv --outdir results_p3_byz/plots

# Controlled 9-process WAN/BFT approximation. Smoke is 32 configs / 2 rounds / 1 seed;
# full is the 288-cell matrix (4 aggregators x 2 f x 2 Sybil x 6 attacks x 3 seeds).
wan-bft-smoke:
	cd experiments/fed_eval && $(PY) run_wan_bft.py --outdir results_wan_bft_smoke --rounds 2 --seeds 42 --retries 3

wan-bft-full:
	cd experiments/fed_eval && $(PY) run_wan_bft.py --outdir results_wan_bft --rounds 3 --seeds 42 43 44 --retries 3

build:
	$(CARGO) build --workspace
	cd control-plane && $(GO) build ./...

lint:
	$(CARGO) fmt --all --check
	$(CARGO) clippy --workspace --all-targets -- -D warnings
	cd control-plane && $(GO) vet ./...

contract:
	$(PY) scripts/validate_contract.py

licenses:
	$(PY) scripts/check_core_licenses.py

helm-gateway-check:
	@bash scripts/helm_gateway_check.sh

fmt:
	$(CARGO) fmt --all --check
	cd control-plane && $(GO) fmt ./...

clean:
	$(CARGO) clean
	rm -rf control-plane/tmp

two-node:
	$(PY) scripts/two_node_split_harness.py

failover:
	$(PY) scripts/two_node_failover_test.py

authz:
	$(PY) scripts/two_node_authz_test.py

parity:
	$(PY) scripts/two_node_parity_test.py --trials 3

phase2: failover authz parity

fl-beta:
	$(PY) scripts/fl_beta_acceptance.py

fl-real-env:
	$(PY) -m venv .venv-fl
	.venv-fl/bin/python -m pip install -r requirements-fl.txt

fl-llama-build:
	LLAMA_SRC="$(FL_REAL_LLAMA_SRC)" LLAMA_COMMIT="$(FL_LLAMA_COMMIT)" \
		$(SH) scripts/fl_llama_build.sh

fl-real-env-check:
	$(PY) scripts/fl_real_env_check.py --venv "$(or $(FL_REAL_PYTHON),/tmp/flvenv312/bin/python)" \
		--llama-src "$(FL_REAL_LLAMA_SRC)"

# Full FL Beta gate: the fast 2D harness (fl-beta) plus the real
# HF/PEFT trainer, Go coordinator, and llama.cpp engine load (fl-beta-real).
# External prerequisites are documented in docs/PHASE3_FL_REAL_CONTRACT.md;
# this target is intentionally outside the default verify/CI gate.
fl-beta-real:
	@if [ -z "$(FL_REAL_PYTHON)" ]; then \
		echo "error: no FL python found; run 'make fl-real-env' or set FL_REAL_PYTHON" >&2; \
		exit 2; \
	fi
	FL_VENV="$(FL_REAL_PYTHON)" LLAMA_SRC="$(FL_REAL_LLAMA_SRC)" \
		"$(FL_REAL_PYTHON)" scripts/fl_beta_real_acceptance.py

fl-beta-full: fl-beta
	@$(MAKE) fl-beta-real

# ---------------------------------------------------------------------------
# Agent D — security, supply chain, and hardening (append-only)
# ---------------------------------------------------------------------------
FUZZ_TIME ?= 20s
FUZZ_TIMEOUT ?= 90s
RUST_FUZZ_INPUTS ?= 200
SBOM_DIR ?= build/sbom
RELEASE_DRY_RUN ?= 1

.PHONY: security sbom sbom-check test-mtls mtls-demo fuzz fuzz-go fuzz-rust license-self-test sign-release

license-self-test:
	$(PY) scripts/check_core_licenses.py --self-test

SBOM_VERSION ?= $(VERSION)

sbom:
	@mkdir -p $(SBOM_DIR)
	$(PY) scripts/sbom.py all --out $(SBOM_DIR) --version $(SBOM_VERSION)

sbom-check:
	$(PY) scripts/sbom.py check --dir $(SBOM_DIR)

sbom-bin-image:
	@mkdir -p $(SBOM_DIR)
	$(PY) scripts/sbom.py binary --out $(SBOM_DIR)/binary.cdx.json --version $(VERSION)
	$(PY) scripts/sbom.py image --image mohawk-fabric-control-plane:$(VERSION) --out $(SBOM_DIR)/image.cdx.json --version $(VERSION)

test-mtls:
	cd security/mtls && $(GO) test ./...

mtls-demo:
	cd security/mtls && $(GO) run ./cmd/demo

fuzz-go:
	cd fuzz/bridge && $(GO) test -run='^$$' -fuzz=FuzzBridgeContractParse -fuzztime=$(FUZZ_TIME) -timeout=$(FUZZ_TIMEOUT)

fuzz-rust:
	@mkdir -p build/fuzz/corpus
	$(PY) scripts/gen_fuzz_corpus.py --out build/fuzz/corpus
	cd fuzz/rust-harness && CARGO_TARGET_DIR=$(CURDIR)/target $(CARGO) run --quiet -- --corpus ../../build/fuzz/corpus --max-inputs $(RUST_FUZZ_INPUTS) --max-frame 264

fuzz: fuzz-go fuzz-rust

sign-release:
	@scripts/sign_release.sh $(if $(filter 0,$(RELEASE_DRY_RUN)),--publish,--dry-run --force) $(SIGN_EXTRA)

security: license-self-test licenses sbom sbom-check test-mtls fuzz mtls-demo sign-release
	@echo "security targets complete (dry-run signing unless RELEASE_DRY_RUN=0)"

# --- Packaging, install, and clean-room (Agent C) ---
# Appended at the end; existing targets are untouched. C owns these paths and
# does not sign artifacts (Agent D owns signing/SBOM).

.PHONY: package package-check docker-build docker-smoke cleanroom cleanroom-quick sbom-bin-image

VERSION ?= $(shell cat VERSION 2>/dev/null || echo 1.0.0)
PY ?= python3

package:
	$(PY) deploy/package.py build --version $(VERSION)

package-check:
	$(PY) deploy/package.py check --release release/$(VERSION)

docker-build:
	docker build --build-arg MF_VERSION=$(VERSION) -t mohawk-fabric-control-plane:$(VERSION) -f Dockerfile .

docker-smoke:
	$(PY) deploy/docker_smoke.py --version $(VERSION)

cleanroom:
	$(PY) deploy/cleanroom.py --log deploy/evidence/clean-room.log

cleanroom-quick:
	$(PY) deploy/cleanroom.py --skip-docker --log deploy/evidence/clean-room-quick.log

# --- Agent A: production control plane + Gateway (:8000) ---
# Appended at the end; existing targets are untouched. The shared Makefile is
# owned by Parent, so these are additive and reversible.
.PHONY: gateway test-gateway run-gateway

# Build the control plane (:8080) and the Gateway (:8000) into
# control-plane/tmp/ (gitignored; removed by 'make clean').
gateway:
	mkdir -p control-plane/tmp
	cd control-plane && $(GO) build -o tmp/mohawk-control-plane .
	cd control-plane && $(GO) build -o tmp/mohawk-gateway ./cmd/gateway

# Integration tests with the deterministic fake inference worker (no llama
# server, no model weights, no network beyond loopback). Includes the
# fail-closed/no-retry, audit, metrics, and OpenAI shape assertions.
test-gateway:
	cd control-plane && $(GO) test ./internal/gateway/ ./internal/placement/ -count=1 -v

# Run the Gateway in the foreground (env: GATEWAY_ADDR, GATEWAY_API_KEYS,
# GATEWAY_NODES_FILE, GATEWAY_MODELS_FILE, GATEWAY_AUDIT_LOG, ...).
run-gateway:
	cd control-plane && $(GO) run ./cmd/gateway

# --- Agent E: SDK conformance, operator docs, mock smoke benchmark ---
# Appended at the end; existing targets are untouched. Append-only block;
# reversible by removing this block. Does not modify contract, bridge,
# control-plane Go, GUI, packaging, security, or FL scripts.
.PHONY: sdk-conformance bench-smoke

# Official contract validator + all four SDK conformance CLIs + per-SDK tests.
sdk-conformance:
	$(PY) sdk/conformance/run.py --root $(CURDIR)

# Live Gateway mode: the same four SDK suites (manifest/examples/negatives plus
# integration) with integration checks against a real control plane + Gateway +
# worker. Mock-only fault injection stays in the mock path; see
# scripts/sdk_conformance_live.sh.
sdk-conformance-live:
	@bash scripts/sdk_conformance_live.sh

# Controlled mock loopback micro-benchmark. Not a product benchmark.
bench-smoke:
	$(PY) sdk/bench/smoke.py --requests 20

# --- Agent B: GUI operator dashboard -----------------------------------------
# Appended at the end; existing targets are untouched. Append-only block;
# reversible by removing this block. Does not modify control-plane Go,
# packaging, security, SDK, bridge schema, README, or FL targets.
GUI_HOST ?= 127.0.0.1
GUI_PORT ?= 8011

.PHONY: gui-build gui-dev test-gui

# Syntax-check the dashboard assets and mock/smoke scripts; no build output.
gui-build:
	@python3 -m py_compile gui/mock_server.py gui/smoke_test.py
	@if command -v node >/dev/null 2>&1; then node --check gui/js/api.js && node --check gui/js/app.js; fi
	@test -f gui/index.html && test -f gui/css/styles.css
	@echo "GUI static assets OK: gui/"

# Serve the dashboard on :8011. Mock API by default (demo-key is used
# automatically); GATEWAY_URL switches to a live proxy:
#   make gui-dev GATEWAY_URL=http://127.0.0.1:8000
gui-dev:
	@python3 gui/mock_server.py --host $(GUI_HOST) --port $(GUI_PORT) $(if $(GATEWAY_URL),--upstream $(GATEWAY_URL),)

# Start the mock and run the headless smoke test (HTTP/HTML assertions;
# --browser needs Python Playwright + Chromium for the render/screenshot).
test-gui:
	@$(PY) gui/smoke_test.py

# Execute the released linux/arm64 control plane + Gateway under qemu-user.
# Requires qemu-user-static (or set QEMU_AARCH64=/path/to/qemu-aarch64-static).
# The arm64 binaries are static Go binaries; the mock worker is native amd64.
test-arm64-qemu:
	@bash scripts/test_arm64_qemu.sh

# --- Agent C: Gateway packaging smoke ---------------------------------------
# Build both binaries (control plane + Gateway) and run the full path with the
# mock worker: health/version, auth, registration, /v1/models, chat completion.
gateway-smoke:
	@tmp=$$(mktemp -d); trap 'rm -rf "$$tmp"' EXIT; 	version=$$(cat VERSION); arch=$$(go env GOARCH); 	python3 deploy/package.py build --version "$$version" --out "$$tmp" --targets "$$arch" >/dev/null; 	tar -xzf "$$tmp/$$version/mohawk-control-plane_$${version}_linux_$${arch}.tar.gz" -C "$$tmp"; 	python3 deploy/gateway_smoke.py --bin-dir "$$tmp/bin" --expect-version "$$version"

# Real-inference E2E through the Gateway. Requires an OpenAI-compatible
# upstream (default Ollama on 127.0.0.1:11434) with a model; the Gateway,
# control plane, and bridge adapter are all real. Not part of the default
# verify matrix: it needs a model and a few seconds of CPU inference.
gateway-e2e-real:
	@GATEWAY_E2E_REAL_WORKER=1 bash scripts/gateway_e2e.sh

# mTLS end-to-end gate: both listeners require client certificates, the
# Gateway's control-plane link is mTLS, and a TLS-without-CA config refuses to
# start. Requires openssl/curl and builds the Go binaries.
test-mtls-e2e:
	@bash scripts/test_mtls_e2e.sh

# --- Docs/tooling PR: benchmark harnesses + preflight (append-only) ---------
# Additive and reversible: removes only this block. Does not modify Go/Rust,
# the bridge/contract, packaging, or existing targets. bench-edge is a stub
# microbenchmark (no model inference); bench-real is a Gateway-vs-direct
# microbenchmark against a real upstream. Neither is a product benchmark.
.PHONY: bench-edge bench-real preflight verify-full

# Edge microbenchmark: real control plane + Gateway + deterministic stub worker,
# 100 sequential + 64 requests at concurrency 1/8/32, and a >=128 backlog probe.
# Writes build/bench/edge.json with claim_level/microbenchmark/non-claims.
bench-edge:
	@$(PY) scripts/bench_edge.py --out build/bench/edge.json

# Real-inference microbenchmark: Gateway vs the direct OpenAI-compatible upstream
# (same model/prompt/max_tokens), warm, paired/interleaved, streaming TTFT, and
# a concurrency sweep. Starts CP + real bridge worker + Gateway by default and
# requires a model at --direct-url (default Ollama 11434). Writes
# build/bench/real.json; marks INCONCLUSIVE (never a product claim) if the
# proxied path is faster or the harness is confounded.
bench-real:
	@$(PY) scripts/bench_real.py --start-stack --out build/bench/real.json

# Toolchain/Helm/Docker preflight with actionable errors. Helm is required by
# make verify; Docker is optional for verify but required by verify-full.
preflight:
	@set -e; \
	missing=0; \
	for tool in python3 go cargo make; do \
		  if command -v $$tool >/dev/null 2>&1; then \
		    case $$tool in \
		      go) ver=$$(go version 2>&1 | head -1) ;; \
		      *) ver=$$($$tool --version 2>&1 | head -1) ;; \
		    esac; \
		    echo "OK   $$tool: $$ver"; \
		  else \
		    echo "ERROR: missing required tool: $$tool (install it or fix PATH)"; missing=1; \
		  fi; \
		done; \
		if command -v helm >/dev/null 2>&1; then \
		  echo "OK   helm: $$(helm version --short 2>/dev/null || helm version)"; \
		else \
		  echo "ERROR: helm not found on PATH (required by make verify); install Helm 3.13+ or add its directory to PATH (for example /tmp/helmbin)"; missing=1; \
		fi; \
	if command -v docker >/dev/null 2>&1 && docker info >/dev/null 2>&1; then \
	  echo "OK   docker: $$(docker --version)"; \
	elif command -v docker >/dev/null 2>&1; then \
	  echo "WARN docker found but the daemon is not responding; make docker-smoke/verify-full will fail"; \
	else \
	  echo "WARN docker not found; make verify does not need Docker, but make docker-smoke/verify-full do"; \
	fi; \
	exit $$missing

# Full gate: verify (includes the loud Helm check) plus the Docker smoke.
# Requires a running Docker daemon; fails loudly if it is unavailable.
verify-full: verify docker-smoke
	@echo "verify-full: OK"

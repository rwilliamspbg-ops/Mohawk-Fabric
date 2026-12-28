PY ?= python3
CARGO ?= cargo
GO ?= go
FL_REAL_PYTHON ?= $(if $(wildcard .venv-fl/bin/python),.venv-fl/bin/python,$(if $(wildcard /tmp/flvenv312/bin/python),/tmp/flvenv312/bin/python,))
FL_REAL_LLAMA_SRC ?= /home/ryan/.local/llama/src

.PHONY: verify test build lint contract licenses fmt clean two-node failover authz parity phase2 fl-beta fl-real-env fl-beta-full

verify: lint test contract licenses

test:
	cd control-plane && $(GO) test ./...
	$(CARGO) test --workspace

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

# Full FL Beta gate: fast orchestration harness + real HF/PEFT trainer,
# Go coordinator, and llama.cpp engine load. External prerequisites are
# documented in docs/PHASE3_FL_REAL_CONTRACT.md; this target is intentionally
# outside the default verify/CI gate.
fl-beta-full: fl-beta
	@if [ -z "$(FL_REAL_PYTHON)" ]; then \
		echo "error: no FL python found; run 'make fl-real-env' or set FL_REAL_PYTHON" >&2; \
		exit 2; \
	fi
	FL_VENV="$(FL_REAL_PYTHON)" LLAMA_SRC="$(FL_REAL_LLAMA_SRC)" \
		"$(FL_REAL_PYTHON)" scripts/fl_beta_real_acceptance.py
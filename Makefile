PY ?= python3
CARGO ?= cargo
GO ?= go

.PHONY: verify test build lint contract licenses fmt clean two-node failover authz parity phase2 fl-beta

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
#!/usr/bin/env bash
set -euo pipefail
ROOT="${ROOT:-/root/Mohawk-Fabric-perf}"
OUT="${OUT:-/root/fl_sweep_20270101/security}"
mkdir -p "$OUT"
cd "$ROOT"
python3 -m pytest -q \
  experiments/fed_eval/tests/test_secagg_native.py \
  experiments/fed_eval/tests/test_dp_sgd_phase2.py \
  experiments/fed_eval/tests/test_byz_matrix_p3.py \
  experiments/fed_eval/tests/test_p0_security_wiring.py \
  2>&1 | tee "$OUT/pytest.log"
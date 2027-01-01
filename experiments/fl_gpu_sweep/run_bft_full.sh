#!/usr/bin/env bash
set -euo pipefail
ROOT="${ROOT:-/root/Mohawk-Fabric-perf}"
OUT="${OUT:-/root/fl_sweep_20270101/byz_full}"
PARALLEL="${PARALLEL:-8}"
mkdir -p "$OUT"
cd "$ROOT"
python3 experiments/fed_eval/run_byz_matrix.py \
  --config experiments/fed_eval/byz_matrix_larger_gpu.json \
  --preset full \
  --outdir "$OUT" \
  --parallel "$PARALLEL"
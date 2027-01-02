#!/usr/bin/env bash
set -euo pipefail
# Fresh-setup FL GPU sweep.  Export LD_LIBRARY_PATH first on the Vast 4070 image.
ROOT="${ROOT:-/root/Mohawk-Fabric-perf}"
OUT="${OUT:-/root/fl_sweep_20270101}"
mkdir -p "$OUT"
cd "$ROOT"

bash experiments/fl_gpu_sweep/run_larger_63.sh
bash experiments/fl_gpu_sweep/run_throughput.sh
bash experiments/fl_gpu_sweep/run_bft_full.sh
bash experiments/fl_gpu_sweep/run_security.sh

python3 experiments/fl_gpu_sweep/collect_summary.py \
  --larger "$OUT/larger_63_retry" \
  --throughput "$OUT/throughput" \
  --byz "$OUT/byz_full" \
  --out "$OUT/SUMMARY.json"
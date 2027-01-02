#!/usr/bin/env bash
set -euo pipefail
ROOT="${ROOT:-/root/Mohawk-Fabric-perf}"
OUT="${OUT:-/root/fl_sweep_20270101/throughput}"
mkdir -p "$OUT"
cd "$ROOT"
python3 experiments/fed_eval/run_fed_eval.py \
  --methods fedavg --attacks none \
  --seeds 42 43 44 \
  --d-model 320 --n-layers 8 --n-heads 8 --ffn-dim 1280 \
  --seq-len 128 --data-limit 2048 --rounds 1 --clients 3 \
  --central-epochs 1 --local-epochs 1 --batch-size 32 --lr 0.001 \
  --device cuda --parallel 1 \
  --outdir "$OUT"
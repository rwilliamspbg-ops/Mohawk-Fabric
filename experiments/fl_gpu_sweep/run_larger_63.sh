#!/usr/bin/env bash
set -euo pipefail
ROOT="${ROOT:-/root/Mohawk-Fabric-perf}"
OUT="${OUT:-/root/fl_sweep_20270101/larger_63_retry}"
PARALLEL="${PARALLEL:-3}"
mkdir -p "$OUT"
cd "$ROOT"
python3 experiments/fed_eval/run_fed_eval.py \
  --methods fedavg,fedprox:0.01,fedprox:0.1,fedprox:1.0,scaffold,fednova,multi-krum \
  --attacks none,label-flip,scale,sign-flip,gaussian,alie \
  --seeds 42 43 44 \
  --d-model 320 --n-layers 8 --n-heads 8 --ffn-dim 1280 \
  --seq-len 128 --data-limit 512 --rounds 10 --clients 3 \
  --central-epochs 6 --local-epochs 1 --batch-size 32 --lr 0.001 \
  --device cuda --parallel "$PARALLEL" \
  --outdir "$OUT"
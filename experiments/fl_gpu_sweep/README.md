# FL GPU sweep — fresh setup and reproducible runs

Scope: a **controlled FL algorithm/aggregation/poisoning sweep** on a single NVIDIA RTX 4070 12 GB GPU. This is a toy transformer FL simulation, not a production deployment, WAN test, BFT proof, or 7B/LLM training run. The “larger model” is a larger toy transformer than the checked-in 2.78M-parameter baseline; it is not a 7B LLM.

## What is measured

- **126-config sweep** with the larger model: 7 methods × 6 attacks × 3 seeds. (The legacy 63-run grid uses 3 attacks; this run uses all six.)
- **Throughput**: a separate 1-round, fixed-data, larger-model run repeated over 3 seeds; reports wall time, examples/tokens per second, and parameters.
- **BFT scale**: the full 1,440-run Byzantine/Sybil grid (n=10/20, f=1/2/3 or 1/4/6, Sybil 0/2, four aggregators, six attacks, five seeds), with a larger scale model than the smoke preset.
- **Security**: the repository’s FL security tests (native SecAgg, DP-SGD accountant, Byzantine matrix wiring, P0 security wiring) plus `make security` where the toolchain is available.

## Fresh setup

On a fresh CUDA 12.x host with 12 GB+ VRAM:

```bash
export LD_LIBRARY_PATH=/usr/lib/x86_64-linux-gnu:/lib/x86_64-linux-gnu${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}
python3 -m pip install numpy
python3 -m pip install torch==2.3.1 --index-url https://download.pytorch.org/whl/cu121
python3 -m pip install 'cryptography==42.0.8' pytest
git clone https://github.com/rwilliamspbg-ops/Mohawk-Fabric.git
cd Mohawk-Fabric
git checkout 71c6173
```

The explicit `LD_LIBRARY_PATH` is needed on the Vast RTX 4070 image because the image’s `libcuda.so.1` compatibility path can shadow the working driver library; without it PyTorch reports `cudaError... 804` and `CUDA unavailable`. Pin `cryptography==42.0.8` because newer releases removed `X25519PrivateKey.private_bytes_raw` used by the native SecAgg skeleton.

Two compatibility patches are included for torch 2.3.1: `secagg_native.py` casts uint32 exactness checks to int64 (values are bounded by `n*q_max < 2**31`), and the SecAgg test does the same before `torch.equal`. These are test/runtime compatibility fixes, not changes to the aggregation arithmetic.

## Run commands

All commands assume `/root/fl_sweep_20270101` exists and `LD_LIBRARY_PATH` is exported.

### Larger-model 126-config sweep

```bash
python3 experiments/fed_eval/run_fed_eval.py \
  --methods fedavg,fedprox:0.01,fedprox:0.1,fedprox:1.0,scaffold,fednova,multi-krum \
  --attacks none,label-flip,scale,sign-flip,gaussian,alie \
  --seeds 42 43 44 \
  --d-model 320 --n-layers 8 --n-heads 8 --ffn-dim 1280 \
  --seq-len 128 --data-limit 512 --rounds 10 --clients 3 \
  --central-epochs 6 --local-epochs 1 --batch-size 32 --lr 0.001 \
  --device cuda --parallel 3 \
  --outdir /root/fl_sweep_20270101/larger_63_retry
```

Parallel 3 is used because parallel 8 OOMs the 12 GB RTX 4070. Parallel 2 is a fallback.

### Throughput benchmark

```bash
python3 experiments/fed_eval/run_fed_eval.py \
  --methods fedavg --attacks none \
  --seeds 42 43 44 \
  --d-model 320 --n-layers 8 --n-heads 8 --ffn-dim 1280 \
  --seq-len 128 --data-limit 2048 --rounds 1 --clients 3 \
  --central-epochs 1 --local-epochs 1 --batch-size 32 --lr 0.001 \
  --device cuda --parallel 1 \
  --outdir /root/fl_sweep_20270101/throughput
```

Throughput is derived from `fedavg.wall_seconds`, `parameters`, the configured `data_limit`, and `seq_len`:

```text
examples/s = data_limit / fedavg.wall_seconds
tokens/s   = data_limit * seq_len / fedavg.wall_seconds
```

### Full Byzantine/Sybil scale matrix

The repo config `experiments/fed_eval/byz_matrix_larger_gpu.json` has the full n=10/20 grid with a 96/2/4/192 scale model and CUDA.

```bash
python3 experiments/fed_eval/run_byz_matrix.py \
  --config experiments/fed_eval/byz_matrix_larger_gpu.json \
  --preset full \
  --outdir /root/fl_sweep_20270101/byz_full \
  --parallel 8
```

Use `--parallel 4` if the 12 GB host OOMs.

### Security

```bash
python3 -m pytest -q \
  experiments/fed_eval/tests/test_secagg_native.py \
  experiments/fed_eval/tests/test_dp_sgd_phase2.py \
  experiments/fed_eval/tests/test_byz_matrix_p3.py \
  tests/test_p0_security_wiring.py
```

`make security` additionally runs license/SBOM/mTLS/fuzz/signing checks; it needs Go/Rust toolchains and a release environment. This fresh Python-only setup runs the FL security tests unless those toolchains are installed.

## Budget

Record `start` and `stop` UTC timestamps, instance ID, GPU, `dph_total`, disk, and observed hours. The instance used for this sweep is `69427342` (RTX 4070, 12 GB, UK, ~$0.121/h), stopped at 2027-01-01T19:15:25Z; fresh invoice $0.188. Stop/destroy it after the last artifact is copied; do not leave it running. See `BUDGET.md` for the actual ledger and `RESULTS_20270101.md` for the measured results.

## Claim boundary

These results are toy single-process FL simulations with synchronous clients. They are not a WAN deployment, BFT/Sybil-resistance proof, production secure aggregation, DP guarantee, or 7B training result. The 1,440-run matrix is a robustness/aggregation sensitivity sweep, not a proof. See the repository `CLAIM_BOUNDARY.md` and `experiments/fed_eval/README.md`.
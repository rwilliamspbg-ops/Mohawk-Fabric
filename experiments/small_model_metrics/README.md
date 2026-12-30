# Small-model metrics experiment (standalone)

> **EXPERIMENT ONLY.** This directory is a standalone, single-machine demonstration
> of training a small character-level Transformer from scratch and reporting loss,
> perplexity and bits-per-byte, plus a clearly-labelled 2-client FedAvg simulation.
> It is **not** a product claim, **not** a federated-learning deployment, and **not**
> evidence about Mohawk Fabric quality, security, or real-client behavior. The FedAvg
> block is a toy in-process simulation with plain state-dict averaging.

## What this is

- Downloads/verifies Tiny Shakespeare (~1.1 MB, char-level, vocab 65).
- Trains a 4-layer causal Transformer (d_model 192, 4 heads, FFN 768, ~1.82M params)
  from scratch on a 90/10 train/val window split.
- Reports train/val loss (nats/token), validation perplexity, bits-per-byte (bpb),
  and 3 sampled generations.
- Optionally runs a 2-client FedAvg simulation (disjoint row split, 1 local epoch per
  client per round, uniform weight averaging, re-eval) against a centralized baseline
  with the same number of full-data passes. The separate 8-round/3-seed matrix below
  is not compute-matched.

## What this is not

- Not a product/FL benchmark for Mohawk Fabric (core is Rust; this is a separate Python
  experiment that does not touch the FL gate or any core code).
- Not a privacy/security result: no differential privacy, secure aggregation, authentication,
  poisoning/robustness analysis, or network simulation.
- Not a quality judgment: 6 epochs on a 1 MB corpus with a tiny model is far from
  production-scale training; samples are illustrative, not evidence of quality.

## Files

| File | Purpose |
| --- | --- |
| `train_small_lm.py` | Self-contained training/metrics script (stdlib + torch only) |
| `results.json` | Machine-readable metrics, hardware, environment, dataset checksum, samples |
| `samples.txt` | The 3 generations plus the FedAvg final metrics |
| `run.log` | Console log of the recorded run (including the FedAvg per-round curve) |
| `.gitignore` | Keeps the downloaded corpus (`data/`) out of git |

## Dataset

- **Tiny Shakespeare** (char-rnn): https://raw.githubusercontent.com/karpathy/char-rnn/master/data/tinyshakespeare/input.txt
- 1,115,394 bytes, sha256 `86c4e6aa9db7c042ec79f339dcb96d42b0075e16b8fc2e86bf0ca57e2dc565ed`
  (verified by the script; a mismatch warns but still runs).
- Character-level vocab of 65 tokens. Windows are non-overlapping chunks of
  `seq_len + 1` tokens (128 context + 1 target); a seeded 90/10 split gives
  8,714 windows total (7,843 train / 871 val).
- The script downloads the corpus to `experiments/small_model_metrics/data/tinyshakespeare.txt`
  on first run (not committed).

## Model and training

| Setting | Value |
| --- | --- |
| Architecture | Decoder-only Transformer (`nn.TransformerEncoder`, causal bool mask, post-LN blocks, tied embeddings) |
| Layers / d_model / heads / FFN | 4 / 192 / 4 / 768 (head dim 48) |
| Parameters | 1,816,896 (embedding/head tied) |
| Sequence length | 128 tokens |
| Train / val windows | 7,843 / 871 (90/10, seed 42) |
| Optimizer | AdamW, lr 1e-3, weight decay 0.01, grad clip 1.0 |
| Batch size | 32 windows |
| Epochs | 6 centralized; FedAvg 6 rounds x 1 local epoch per client |
| Centralized optimizer updates | 1,476 |
| FedAvg optimizer updates | 1,476 (compute-matched: 2 clients x 738 updates/round) |
| Wall time | 713.6 s (~11.9 min) on the host below |

## Hardware and environment (exact)

This experiment ran on the execution host available to this agent, not on desk-mini B:

- OS/platform: Windows-11-10.0.26300-SP0, AMD64
- CPU: 16 logical cores; torch used 12 threads (`--threads 12`)
- RAM: 25.4 GB total
- Python 3.14.8, torch 2.14.1+cpu (CPU build, no CUDA), no transformers/peft needed
- The B venv `/tmp/flvenv312/bin/python` (torch 2.16.0+cpu, transformers 5.27.1,
  peft 0.22.0) was **not present** on this host, so it was not used. No packages were
  installed for this experiment; torch was already available.

## How to run

From the repo root (Python 3.10+; only `torch` required):

```bash
# syntax check
python3 -m py_compile experiments/small_model_metrics/train_small_lm.py

# quick smoke run (tiny model, 1 epoch, ~20 s)
python3 experiments/small_model_metrics/train_small_lm.py \
  --epochs 1 --seq-len 64 --d-model 64 --n-layers 2 --ffn-dim 128 \
  --outdir /tmp/smoke

# recorded run (same config as results.json; downloads the corpus on first use)
python3 experiments/small_model_metrics/train_small_lm.py \
  --epochs 6 --threads 12 --time-budget 1500 --log-every 1
```

Outputs (`results.json`, `samples.txt`, `run.log` if redirected) are written next to the
script by default; use `--outdir DIR` to override. `--data PATH` uses a local corpus
instead of downloading. `--time-budget SEC` stops training/rounds early and marks
`status` as `completed_time_budget_truncated`. `--no-fedavg` skips the simulation.

## Results (recorded run)

Centralized (6 epochs) and the FedAvg simulation (6 rounds, 2 clients, 1 local epoch each):

| Run | Train nats/token | Val nats/token | Val perplexity | Val bits/byte |
| --- | ---: | ---: | ---: | ---: |
| Centralized | 1.4029 | 1.4729 | 4.36 | 2.1249 |
| FedAvg (final, round 6) | 1.5471 | 1.5851 | 4.88 | 2.2868 |

Validation gap (centralized): 0.0700 nats/token. Val tokens/bytes: 111,488 each
(the corpus is ASCII, so one byte per character).

FedAvg convergence curve (validation nats/token, from `run.log`):

| Round | 1 | 2 | 3 | 4 | 5 | 6 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Val nats/token | 2.4179 | 2.0894 | 1.8805 | 1.7371 | 1.6470 | 1.5851 |
| Val ppl | 11.22 | 8.08 | 6.56 | 5.68 | 5.19 | 4.88 |
| Val bpb | 3.4882 | 3.0144 | 2.7130 | 2.5062 | 2.3761 | 2.2868 |

Interpretation (descriptive, not a product claim): with compute matched at 6 full-data
passes, FedAvg after 6 rounds is behind centralized (1.5851 vs 1.4729 val nats/token),
which is expected for a toy averaging scheme that does 2 client passes per round with a
fresh global average and no server-side scheduling/regularization. More rounds or local
epochs would likely close part of the gap; this experiment does not tune for that.

## Larger model / longer rounds / seed matrix

A second run uses a larger model and more FedAvg rounds, with three seeds:
5 layers, d_model 224, FFN 768, 2,781,440 params; 6 centralized epochs;
8 FedAvg rounds x 2 clients x 1 local epoch; seq 128, batch 32, lr 1e-3;
seeds 42/43/44; three jobs in parallel, 5 threads/job; CPU only (torch
2.14.1+cpu); ~2,950 s per seed (~49 min wall for the matrix).

| Seed | Centralized val | FedAvg val (round 8) | Delta |
| ---: | ---: | ---: | ---: |
| 42 | 1.4354 | 1.4593 | +0.0240 |
| 43 | 1.4604 | 1.4482 | -0.0122 |
| 44 | 1.4394 | 1.4521 | +0.0128 |
| Mean ± std | 1.4450 ± 0.0134 | 1.4532 ± 0.0057 | +0.0082 ± 0.0185 |

FedAvg after 8 rounds is close to centralized; the mean delta is small and the
sign is not consistent across seeds (seed 43 is better for FedAvg). This is a
convergence read, not a compute-matched FL benchmark: 8 FedAvg rounds x 2
half-data clients = 8 full-data passes vs 6 centralized epochs. Per-epoch
centralized and per-round FedAvg metrics, throughput, and peak tracemalloc are
in `matrix/seed_*/results.json`; the aggregate is `results_matrix.json` /
`matrix_summary.txt`. `run_matrix.py` adds the seed aggregation.

Metrics added: per-epoch centralized val loss/ppl/bpb, per-round FedAvg val
loss/ppl/bpb, centralized tokens/s and updates/s, peak tracemalloc, device, and
seed mean/std. `--device auto|cpu|cuda` selects the device (CUDA when available);
this run was CPU-only.

## 3-client Dirichlet non-IID test

Two single-process FedAvg runs with 3 clients, 2,781,440 params, 6 centralized
epochs, Dirichlet alpha=1.0 client shards (min 50 windows), and 3 seeds:
6 rounds (3 clients x 1 epoch x 6 rounds = 6 full-data passes, comparable to
6 central epochs) and 10 rounds (10 full-data passes vs 6 central epochs, not
compute-matched). CPU, 5 threads/job, 2-3 parallel jobs.

| Run | Centralized val | FedAvg final | FedAvg - central |
| ---: | ---: | ---: | ---: |
| 6 rounds | 1.4450 ± 0.0134 | 1.6147 ± 0.0165 | +0.1697 ± 0.0281 |
| 10 rounds | 1.4425 ± 0.0100 | 1.4745 ± 0.0078 | +0.0321 ± 0.0172 |

Per-seed 10-round results (client window counts in order):

| Seed | Client sizes | Central | FedAvg | Delta |
| ---: | ---: | ---: | ---: | ---: |
| 42 | 4258 / 2211 / 1374 | 1.4345 | 1.4766 | +0.0421 |
| 43 | 1410 / 1845 / 4588 | 1.4537 | 1.4659 | +0.0122 |
| 44 | 1987 / 2269 / 3587 | 1.4392 | 1.4811 | +0.0419 |

Six rounds leaves a large non-IID gap; ten rounds reduces it to ~0.03, with all
three seed deltas positive but small. Final per-client train losses at round 10
are ~1.45-1.51, so the residual is mostly global/val and client drift rather
than one dead client. This is a toy single-process FedAvg: no client sampling,
stragglers, poisoning, robust aggregation, secure aggregation, or network. IID
and 20+ rounds are the next comparisons.

Files: `fl3_client_6round/` and `fl3_client_10round/` (per-seed `results.json`,
`run.log`, aggregate `results_matrix.json`/`matrix_summary.txt`).

Samples (full text in `samples.txt`; temperature 0.8, top-k 40, seeded):

```text
--- sample 1 | prompt 'ROMEO:' | seed 42 ---
ROMEO:
Is look you to you more course.

SAMPSON:
I'll kill be a thee that to come of your man.

GLOUCESTER:
This Tis's
Let is the procle's and well leave, a more harm;
In the hath mids forth thy chopess, bu

--- sample 2 | prompt 'First Citizen:' | seed 43 ---
First Citizen: what is the lost hands left before
Merjury'd us thou there doliver the disgueshers,
But, damning too the petty sad in this stres?

BRUTUS:
What thou dest
Which is mad thunds you sets herefore, sorrow

--- sample 3 | prompt 'All:' | seed 44 ---
All:
The right-tongeth of shall be stood contructe's his deadam;
And conture it do and bany him the noble lute:
And no open hurters' subjects and gentlemble neither.

GREMIO:
Gentlemio's stamber the isemb
```

## Limitations

- Toy scope: one process, two in-memory models, uniform averaging, equal client weights,
  1 local epoch/round, 6 baseline / 8 matrix rounds, 3-client non-IID 6/10-round
  Dirichlet tests, no network/transport, no authentication, no secure aggregation,
  no privacy budget, no client sampling/straggler/poisoning/robustness testing.
  The 10-round non-IID run is not compute-matched (10 vs 6 full-data passes), and
  the 6-round run is only approximately matched (6 full-data passes).
- Centralized baseline and FedAvg are trained from the same architecture/settings, but
  FedAvg is not tuned (rounds/local epochs/lr) and is not compute-identical at the
  optimizer-step level beyond the pass count noted above.
- 6 centralized epochs / 8 FedAvg rounds in the matrix, 6/10 non-IID rounds for
  the 3-client test, fixed lr, no
  validation-based early stopping or hyperparameter search; non-overlapping
  windows; no dropout. Three seeds only; results differ with seeds/epochs, and
  the matrix delta is within seed noise.
- Char-level, 1 MB corpus, tiny model: low absolute quality is expected; do not read
  samples or metrics as product quality or as a benchmark of Mohawk Fabric.
- bpb uses exact per-token UTF-8 byte lengths (1 byte/token here because the corpus is
  ASCII). Perplexity is `exp(mean nats/token)`.
- Hardware-specific timing; not comparable to GPU runs or to the B venv (different
  torch version/thread count). This host had 16 logical cores / 25.4 GB RAM.
  CPU-only: no CUDA/ROCm in this environment; the AMD 860M is exposed through
  Vulkan/OpenCL but there is no PyTorch backend, so the larger run is CPU.

## Reproducibility notes

- Seed 42 for data split and model init; generation seeds 42/43/44.
- Data order is shuffled per epoch with the global torch seed; results are reproducible
  on the same torch/CPU build, not bit-exact across builds/thread counts.
- Exact recorded command:

```bash
python3 experiments/small_model_metrics/train_small_lm.py \
  --epochs 6 --threads 12 --time-budget 1500 --log-every 1

# larger/longer/3-seed matrix (writes matrix/seed_*/results.json + aggregate)
python3 experiments/small_model_metrics/run_matrix.py \
  --seeds 42 43 44 --epochs 6 --fedavg-rounds 8 \
  --d-model 224 --n-layers 5 --ffn-dim 768 \
  --threads-per-job 5 --parallel 3 --time-budget 3600 \
  --outdir /tmp/matrix_v2
```

- PR: #19 — https://github.com/rwilliamspbg-ops/Mohawk-Fabric/pull/19

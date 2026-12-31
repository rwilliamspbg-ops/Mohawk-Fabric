# P2 — Proper DP-SGD in `experiments/fed_eval` (toy harness)

Status: **implemented, locally verified, and pushed**, and not part of the
63-run matrix** (the matrix runner defaults to `dp-mode=none` when no DP flags are given; legacy DP flags without `--dp-mode` select `update-noise`). This is Phase 2
"proper DP" only: client-side per-example clipping, Gaussian noise on the
clipped sum, and a sampling-aware RDP accountant. No Byzantine aggregator,
Sybil, WAN, or native SecAgg semantic changes were made.

The implementation adds:

- `experiments/fed_eval/dp_accountant.py` — integer-order sampled-Gaussian RDP
  (log-space binomial sums), `(epsilon, delta)` accounting, and sigma solving.
- `experiments/fed_eval/dp_sgd.py` — `train_local_dp_sgd`, per-example gradient
  clipping, noise on the clipped sum, plan construction/validation, and the
  Poisson sampler.
- `experiments/fed_eval/fed_eval.py` — `--dp-mode {none,update-noise,dp-sgd}`,
  DP flags, per-client plans, metadata, SecAgg/DP composition, and provenance.
- `experiments/fed_eval/run_fed_eval.py` — matrix flags and DP-labelled rows;
  default remains `none`.
- `experiments/fed_eval/bench_dp_modes.py` — fixed-config mode/epsilon benchmark
  and artifact writer.
- `experiments/fed_eval/tests/test_dp_sgd_phase2.py` — 16 tests (14 fast, 2
  slow utility).
- `experiments/fed_eval/results_p2_dp_sgd/mode_matrix.json` and
  `epsilon_table.csv` — generated benchmark artifacts.

## Mode matrix (no ambiguity)

| `--dp-mode` | What runs | Accounting | Epsilon/delta | Status |
|---|---|---|---|---|
| `none` (default) | Plain FedAvg, no DP noise | none | `null` | Preserves the 63-run baseline; bit-identical to HEAD on the pinned tiny config. |
| `update-noise` | Legacy Gaussian noise added to the **per-client update** after clipping the full update | **none** (non-accounting) | `null` | Kept for regression/compat; `--dp-epsilon` is a legacy single-mechanism sigma heuristic, **not a DP guarantee**. |
| `dp-sgd` | Per-example gradient L2 clip, sum, Gaussian noise `sigma*C` on the sum, divide by the sampled batch size, step | Integer-order sampled-Gaussian RDP, Poisson sampling, per-client and worst-case overall | Computed from the actual sigma/q/steps/delta; solved when `--dp-epsilon` is given | Formal **mechanism-level** RDP under the stated assumptions; toy-only, not a product/deployment guarantee. |

`dp-sgd` supports **FedAvg only**, `--attack none`, `--dropout 0`, no BFT
protection. FedProx/SCAFFOLD/FedNova/Multi-Krum, attacks, dropout, or BFT are
hard errors (`ValueError`), never silent fallbacks.

## How the DP-SGD step works

For each local step, with batch `B` sampled Poisson(q) from the client shard of
size `N`:

1. Compute per-example gradients of the mean CE loss (via `torch.func.vmap`
   over the example dimension, chunked for memory).
2. Clip each per-example gradient to L2 norm `C`; sum the clipped gradients.
3. Add independent Gaussian noise with std `sigma * C` to **every element of the
   sum** (not to an already-finished client update).
4. Divide the noisy sum by the actual sampled batch size and assign it to
   `.grad`; optimizer step.

The accountant's `sigma` is defined on the sum (noise std `sigma*C`), which is
the standard DP-SGD convention. `dp_sgd_step` returns the clipped-sum L2, noise
L2, max per-example norm, and clipped-example count so tests/audits can verify
the mechanism. A test compares `sigma=0` to a manual SGD step on the clipped
sum and checks the `sigma>0` noise L2 against `C*sqrt(numel)`.

## Sampling and steps

- Default: `q = min(1, dp_batch_size / N)` per client and
  `steps_per_epoch = ceil(N / dp_batch_size)`; total nominal steps per client
  = `local_epochs * rounds * steps_per_epoch`.
- `--dp-sample-rate q`: every client uses that Poisson rate; steps per epoch =
  `max(1, ceil(1/q))` (1 when q=1); total = `local_epochs * rounds * steps_per_epoch`.
- The sampler draws each example independently with probability q (Poisson).
  The accountant uses that q and the exact nominal step count. Fixed-size/
  shuffled without-replacement batches are **not** used in `dp-sgd`, so no
  without-replacement amplification claim is made.
- Empty Poisson batches skip the optimizer update but still count as a nominal
  step in the accountant (conservative). `executed_optimizer_steps` and
  `empty_steps` are reported; `executed + empty == sum(plan steps)`.
- Per-client q/steps/epsilon are reported; the overall epsilon is the **max**
  over clients (the guarantee for any one client). The per-client rows are in
  the result metadata and the benchmark JSON.

## Accountant

`dp_accountant.py` implements the Mironov–Talwar–Zhang sampled Gaussian RDP
for integer orders `alpha = 2..max_order` (default 256):

```
log A_alpha = logsumexp_k [ log C(alpha,k) + k*log(q) + (alpha-k)*log(1-q)
                           + (k^2-k)/(2*sigma^2) ]
RDP = log A_alpha / (alpha - 1)
epsilon = min_alpha [ steps*RDP - (log(delta)+log(alpha))/(alpha-1)
                     + log((alpha-1)/alpha) ]
```

It is validated against the TensorFlow Privacy docstring example
(`(q, sigma, steps) = (1e-5, 1.0, 10), (1e-4, 3.0, 4)`, delta 1e-5, orders
2..32): the minimum is **0.33634406339259515 at order 23**, matching the
reference. The q=1 closed form is `alpha/(2*sigma^2)` (e.g. sigma=10 gives
0.01 at alpha=2 and 0.04 at alpha=8). `solve_sigma_for_epsilon` bisects and
the test checks a round-trip (q=0.01, steps=100, target 1.0 → sigma
1.0972419669066398, achieved 1.0 within 1e-9).

Limits of the accountant: integer orders only (no PLD / fractional-alpha
series); it accounts for the sampled Gaussian mechanism and the reported
Poisson sampling/steps, **not** SecAgg quantization, SecAgg dropout/participation,
malicious clients, or a product deployment. The native SecAgg quantization is
a deterministic post-processing error on top of the DP mechanism; the DP
epsilon is for the pre-quantization noisy update. The reported epsilon is the
worst-client RDP epsilon, not a composition across clients and not a
participation-privacy claim.

## Composition with FedAvg/local epochs and SecAgg

- **FedAvg/local epochs:** each client's local steps are the sampled Gaussian
  mechanisms in its plan; the server average is deterministic post-processing
  and does not increase epsilon. The plan composes `local_epochs * rounds *
  steps_per_epoch` nominal steps per client. The global model's per-client
  guarantee is the worst-client epsilon.
- **Toy SecAgg:** additive pairwise masks sum to zero, so the masked average
  equals the plain average of the noisy updates; the DP result is identical
  (measured bit-for-bit on the 2-round/128 toy-vs-none dp-sgd rows). Toy is an
  algebraic baseline, **not secure aggregation/SMPC**, and the last client is
  unmasked for odd counts.
- **Native SecAgg:** each client's noisy update is quantized (default
  `q_scale=65536`) and clamped to a q_max derived from `6*sigma*C + 10`,
  masked, and modularly summed; the coordinator sees only the sum. The DP
  noise is added **client-side, before native quantization/masking**, at
  per-client per-local-step granularity. Quantization error is ~`0.5/q_scale`
  (measured `7.53e-6` in the benchmark); the server average is
  deterministic post-processing of the quantized noisy updates. Native mode is
  a single-process semi-honest skeleton (abort-and-retry dropout; no
  malicious-client defense); dropout before masks changes the live set/average
  and is **not** in the DP accountant, while dropout after masks aborts/retries
  the round. The DP claim is per client's data under the mechanism, not
  participation/identity privacy.
- **None:** plain FedAvg averaging of client updates; DP noise (if any) is
  client-side before averaging; averaging is post-processing.

## Measured results (fixed tiny config, CPU)

Config: seed 42, 3 clients, 6 rounds, `data_limit=256`, local/central epochs
1, batch 16, small `TinyCausalLM` (d_model 32, 1 layer, 2 heads, ffn 64,
seq_len 32), lr 0.01, wd 0, secagg none unless noted, threads 1, CPU. The
centralized baseline is 3.191867 nats/token. Full artifacts:
`results_p2_dp_sgd/mode_matrix.json` and `epsilon_table.csv`.

| mode | sigma | q_worst / steps_worst | epsilon | val (nats/token) | delta vs central | wall |
|---|---:|---:|---:|---:|---:|---:|
| none | — | — | null | 2.907564 | -0.284303 | 3.61s |
| update-noise (sigma 0.5) | 0.5 | — | null | 4.779697 | +1.587829 | 1.32s |
| dp-sgd sigma 1.0 | 1.0 | 0.32 / 24 | 13.025110 | 3.205253 | +0.013386 | 4.03s |
| dp-sgd sigma 0.5 | 0.5 | 0.32 / 24 | 55.007201 | 3.138434 | -0.053433 | 3.45s |
| dp-sgd target epsilon 3.0 | 2.658689 (solved) | 0.32 / 24 | 3.000000 (target 3.0) | 3.432617 | +0.240750 | 9.05s |
| dp-sgd sigma 1.0 + toy | 1.0 | 0.32 / 24 | 13.025110 | 3.205253 | +0.013386 | 3.52s |
| dp-sgd sigma 1.0 + native | 1.0 | 0.32 / 24 | 13.025110 | 3.205253 | +0.013386 | 4.11s |

All dp-sgd rows: 96 executed steps, 0 empty, 96 plan steps; per-client epsilon
equals the accountant for that client's q/steps/delta; overall equals the worst
client. The native row verifies the quantized aggregate against the plaintext
mean (`verified_against_plaintext=true`) with quantization error `7.53e-6`.
The toy row is identical to the plain-average dp-sgd row at this precision.

Interpretation for this tiny toy model: sigma 1.0 costs ~0.298 nats/token vs
none at epsilon 13.0; sigma 0.5 is cheaper in utility (0.231 nats) but has
epsilon 55.0; the solved epsilon-3 run costs ~0.525 nats. These are toy
utility observations, not a general privacy/utility tradeoff or a deployment
claim. The legacy `update-noise` sigma 0.5 run diverges at 6 rounds on this
tiny model (val 4.7797) and is non-accounting; it is retained only for
regression/compat, not as a DP row.

## Tests / regression pins

`experiments/fed_eval/tests/test_dp_sgd_phase2.py` (16 tests: 14 fast, 2 slow):

- Accountant: TF Privacy reference example (0.33634406339259515 @ order 23),
  q=1 closed form, monotonicity in steps/sigma, solve round-trip, reproducibility.
- Clipping: per-example clipped sum matches a loop reference (max diff < 1e-5),
  norms match, clipping active; `dp_sgd_step` sigma=0 equals a manual SGD step
  on the clipped sum, sigma>0 adds noise with the expected L2 scale.
- Plan/accountant consistency: per-client epsilon equals `account(q, steps,
  delta)`; overall equals the worst client; epsilon solving hits the target;
  sample-rate override uses q=0.5 and 2 steps/epoch.
- Failure behavior: FedProx/Multi-Krum, attack, BFT, dropout, missing sigma or
  epsilon, non-positive clip/batch/sample-rate, empty/zero shards, invalid
  delta, zero rounds all raise `ValueError` with specific messages.
- Legacy flag defaults: omitting `--dp-mode` with `--dp-sigma`/`--dp-clip`/
  `--dp-epsilon` selects `update-noise` with epsilon None; an explicit
  `dp-mode=none` wins. Both are pinned.
- Mode selection: `update-noise` has epsilon None / accountant `none` /
  `per_example_clipping=False`; `dp-sgd` has a computed epsilon, per-example
  clipping, sum noise, and accountant-consistent per-client values. The legacy
  epsilon-to-sigma update-noise run is still non-accounting.
- Regression: the tiny none config (3 clients, 2 rounds, data_limit 128, batch
  16, seed 42) is bit-identical to HEAD `dde48cb` (val 3.2857491970062256,
  central 3.296808958053589, delta -0.01106 at the result's 6-decimal rounding).
  The matrix runner defaults to none: its summary CSV has no `dp_mode` column
  and the per-config result equals a direct none run; a dp-sgd matrix run
  labels `dp_mode=dp-sgd` and includes `dp_epsilon_mean`/`dp_sigma_mean`; a
  dp-sgd run with BFT protection exits 2 with an error and no fallback/chart.
  The all-none summary CSV header is unchanged.
- Composition: dp-sgd toy equals dp-sgd none (2 rounds/128) within 1e-6;
  native verifies the quantized aggregate and records q_scale/q_max/quantization
  error; `_dp_secagg_metadata` states the noise granularity/claim for none,
  toy, and native.
- Utility (slow): 6 rounds/256 dp-sgd sigma 1.0 is finite and within 0.5 nats
  of the none baseline (observed 0.298); the 6-round update-noise test asserts
  non-accounting metadata and a changed training result.

Fast gate: `python -m pytest -q experiments/fed_eval/tests/test_dp_sgd_phase2.py -m "not slow"`
(14 passed; ~36s including the matrix subprocess tests). Slow/utility:
`-m slow` (2 passed; ~15s). Full file: 16 passed (~43s).

## Reproduction

```bash
# mode/epsilon benchmark (6 rounds, data_limit 256; ~30s)
python experiments/fed_eval/bench_dp_modes.py \
  --outdir experiments/fed_eval/results_p2_dp_sgd

# fast DP tests / slow utility
python -m pytest -q experiments/fed_eval/tests/test_dp_sgd_phase2.py -m "not slow"
python -m pytest -q experiments/fed_eval/tests/test_dp_sgd_phase2.py -m slow

# single run: dp-sgd with solved epsilon 3
python experiments/fed_eval/fed_eval.py \
  --method fedavg --attack none --rounds 3 --clients 3 --local-epochs 1 \
  --batch-size 16 --lr 0.01 --data-limit 256 --threads 1 --device cpu \
  --secagg-mode none --dp-mode dp-sgd --dp-epsilon 3.0 --dp-clip 1.0 \
  --dp-batch-size 16 --out /tmp/dp_eps3.json

# matrix runner: default none preserves the 63 baseline; DP rows are explicit
python experiments/fed_eval/run_fed_eval.py --methods fedavg --attacks none \
  --seeds 42 --rounds 2 --clients 3 --data-limit 128 --threads 1 \
  --device cpu --secagg-mode none --outdir /tmp/matrix_none
python experiments/fed_eval/run_fed_eval.py --methods fedavg --attacks none \
  --seeds 42 --rounds 2 --clients 3 --data-limit 128 --threads 1 \
  --device cpu --secagg-mode none --no-bft-protection \
  --dp-mode dp-sgd --dp-noise-multiplier 1.0 --dp-clip 1.0 --dp-batch-size 16 \
  --outdir /tmp/matrix_dp
```

The 63-run command is unchanged and defaults to `--dp-mode none`; with no DP
flags the matrix CSV keeps the old header, and with a DP row it adds
`dp_mode`, `dp_epsilon_mean`, and `dp_sigma_mean`.

## Provenance / limits

- Git: `9aef139989577276037944965814ec130a798433` on branch
  `experiment/fed-eval-secure-dp-sybil`; working tree clean at benchmark
  measurement (Phase 2 code committed; benchmark artifact committed separately).
- Hardware: Windows 11, AMD64 Family 26 Model 96 (Ryzen AI 7 350 class),
  CPU-only, torch 2.14.1+cpu, Python 3.12.0, threads 1.
- Seeds: 42 (benchmark/tests); matrix default none uses the existing 42/43/44.
- Toy single-process simulation; no product FL/WAN/security/DP deployment claim.
- DP limits: mechanism-level integer-order RDP under Poisson sampling,
  per-example L2 clipping, FedAvg-only, attack=none, dropout=0, no BFT, and
  the reported step count; no SecAgg quantization/dropout/participation or
  malicious-client accounting; no PLD/fractional-alpha; no product/deployment
  guarantee. `update-noise` is non-accounting and epsilon is None by design.
- No Byzantine/Sybil/WAN changes; no native SecAgg semantic changes beyond the
  q-bound/quantization metadata integration seam for dp-sgd.
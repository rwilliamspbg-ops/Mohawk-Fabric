# Phase 3 — Byzantine / Sybil Evaluation (toy single-process)

Status: **implemented locally, not pushed, not merged**. This report is about the
toy harness only. It does **not** claim BFT, Sybil resistance, a robustness
guarantee, production deployment, real WAN behavior, or real DP guarantees.

Scope: `experiments/fed_eval` single-process FedAvg with integer client counts,
toy models/data, and the robust-aggregation/attack registries described below.
The 63-run default matrix (Phase 0-2) is unchanged: 63 configs, F=1/S=0,
aggregator `None`, DP/SecAgg `none`; new Phase 3 flags are optional.

## 1. What was added

- `robust_aggregation.py` — extensible aggregator registry/interface
  (`Aggregator`, `AggregationResult`, `supported_aggregators`, `get_aggregator`):
  `fedavg` (no-BFT/vulnerable baseline), `fednova` (registered), `multi-krum`,
  `coordinate-median`, `trimmed-mean`. Unknown names fail fast. Multi-Krum
  selects `n-f`, averages the retained set, and preserves the legacy score-order
  metadata (`selected_score_order`) while the mean uses the sorted retained set
  (bitwise-compatible with the pre-Phase-3 summation).
- `byz_attacks.py` — attack registry/hooks/validation:
  `none`, `label-flip`, `scale`, `sign-flip`, `gaussian`, `alie`. Every
  Byzantine client (including Sybil clones) gets the attack; `none` leaves all
  clients untouched. ALIE is adaptive within a round (honest-update reference),
  not an adversary-model/convergence proof.
- `fed_eval.py` / `run_fed_eval.py` — separate `--byzantine-f` and
  `--sybil-identities` flags (plus deprecated aliases), explicit `--aggregator`,
  attack/DP/SecAgg guards, per-round participant/role/retention/Byz-inclusion
  metadata, and the `AggregationResult` consumers. `--byzantine-f` and
  `--sybil-identities` are independent; Sybil identities are extra cloned IDs
  appended after nominal clients, always Byzantine, never substituted for honest
  clients, and not counted in nominal F.
- `byz_matrix.json` + `run_byz_matrix.py` + `byz_worker.py` — matrix grid,
  per-run worker, CSV/JSONL/JSON artifacts, failure recording/exit codes, and
  `--resume`/`--max-configs`/`--parallel`.
- `plot_byz_matrix.py` — dependency-free SVG plots (delta by aggregator, honest
  retention, robust-vs-baseline) plus a `summary.md` reading guide/cell table.
- `tests/test_byz_matrix_p3.py` — 20 fast CPU tests; `tests/fixtures/p0_default_tiny_expected.json`
  — pre-Phase-3 golden fixture (2-round tiny config) for the default path.
- `.github/workflows/fed-eval-p3.yml` — fast job (20 tests + 12-config smoke/plot)
  and a dispatch/weekly slow job (full 1,440-run matrix + plots).
- `Makefile` — `fed-eval-p3-fast` (tests + 12-config smoke + plot) and
  `fed-eval-p3` (fast + full matrix + plots).
- Docs: `P13_BYZANTINE_SYBIL.md` (this file), pointers in `CLAIM_BOUNDARY.md`,
  `PHASE_STATUS.md`, and `README.md`.

Guards / failure modes (explicit, no silent FedAvg fallback):

| Combination | Behavior |
|---|---|
| `trimmed-mean` with `f > (n-1)/2` (i.e. `n < 2f+1`) | ValueError |
| `coordinate-median` with `f >= n/2` | ValueError |
| `multi-krum` with `f >= n` | ValueError; harness uses `min(f, n-1)` |
| unknown aggregator/attack | ValueError / argparse error |
| `--byzantine-f` and `--byzantine-clients` together | conflict error (exit 1) |
| `dp-sgd` + Sybil or `dp-sgd` + non-`none` attack | ValueError |
| `toy`/`native_secagg` + robust aggregator | ValueError |
| impossible grid (`f >= n`, etc.) | recorded failure, runner exit 2 |

The 63-run default is untouched: `run_fed_eval.py --dry-run` still prints 63
configs with F=1/S=0, aggregator `None`, DP/SecAgg `none`; the new flags do not
mutate those defaults. The default path matches the pre-Phase-3 fixture bitwise
for the tiny 2-round config (`fedavg_val` 3.2113955387702355, `delta`
0.019528, including `multi_krum_selected` score-order metadata).

## 2. Matrix design

`byz_matrix.json` presets:

- `full`: n {10,20}; f {10:[1,2,3], 20:[1,4,6]} (includes floor(n/5) and
  floor(n/3)); Sybil {0,2}; aggregators {fedavg, multi-krum, coordinate-median,
  trimmed-mean}; attacks {none, label-flip, scale, sign-flip, gaussian, alie};
  seeds {42,43,44,45,46}. Expected: 288 cells / 1,440 runs (5 seeds each).
- `smoke`: n [5], f {5:[1]}, Sybil {0,1}, the same 4 aggregators/6 attacks,
  seed [42]; 48 runs / 12 cells.
- `max-configs` truncates the grid for quick smoke runs.

Template (both presets): method fedavg, 6 rounds, 1 central/local epoch, batch
32, lr 0.01, seq_len 48, d_model 48, 1 layer, 4 heads, ffn 96, data_limit 256,
threads 1, device cpu, secagg none, dp none. These are toy settings, not a
model-quality benchmark.

Artifacts in `results_p3_byz/`:

- `runs.jsonl` — one record per run: cell, seed, ok/error, wall_seconds, full
  config, and the per-run result (val/delta/central/participation/retention/
  Byz-inclusion/aggregation/effective aggregation, plus git SHA/dirty/env).
- `runs.csv` — flat per-config table with the same key columns.
- `summary.csv` — 288 cell rows with: n/f/Sybil/F/honest/n_participants,
  aggregator/attack, n_seeds/ok/failed/status, central/fedavg/delta/wall stats,
  honest participation/retention stats, Byzantine-inclusion stats,
  `attack_impact_mean/std/min/max` (paired against the same aggregator/n/f/Sybil
  cell with `attack=none`), `baseline_delta_mean` (FedAvg no-BFT mean for the
  same n/f/Sybil/attack), and `robust_vs_baseline_mean` (robust delta mean minus
  the FedAvg no-BFT mean for non-FedAvg aggregators).
- `results.json` — matrix grid, git/environment, per-cell metrics, failures,
  comparisons, and metadata.
- `matrix_meta.json` — preset/template/grid/environment/git/provenance.
- `plots/*.svg` + `summary.md` — plots and a readable table/reading guide.

`attack_impact` is a paired per-seed difference
(`delta_attack_seed - delta_none_seed` for the same aggregator/n/f/Sybil), so it
is not a cross-aggregator comparison; `robust_vs_baseline_mean` is the
robust-vs-FedAvg comparison. The full grid has a `none` cell for every
aggregator/n/f/Sybil, so all 288 cells have populated impacts (288/288).

## 3. Results (final full matrix)

Command (final artifact):

```bash
python3 run_byz_matrix.py --preset full --outdir results_p3_byz --parallel 12
# [byz-matrix] 1440/1440 runs ok, 288 cells, 0 failures -> results_p3_byz (347.0s)
```

- 1,440/1,440 runs ok, 288/288 cells `ok`, 0 partial/failed, 288/288
  `attack_impact_mean` populated, plots generated (3 SVGs parse as XML +
  `summary.md`).
- Git at generation: `acffbc6071bb7a5e78b8a06b9ebfbaf2b381ea5c`,
  dirty=true (the new Phase 3 files/results were uncommitted at generation).
  Environment: Windows 11 AMD64, Python 3.14.8, torch 2.14.1+cpu, threads=1,
  CPU-only. Seeds 42-46. These are recorded in `matrix_meta.json` and each
  `runs.jsonl` provenance; the final local commit (if made) is a documentation/
  commit-only change relative to these per-run numerics.

Headline rows (5-seed means; toy, no CIs/statistical generalization):

| n | f | Sybil | aggregator | label-flip delta | sign-flip delta | robust-vs-FedAvg (sign) | honest retention (sign) | Byz included (sign) |
|---:|---:|---:|---|---:|---:|---:|---:|---:|
| 10 | 1 | 0 | fedavg | +0.0353 | +0.0716 | 0.0 | 1.000 | 1.0 |
| 10 | 1 | 0 | multi-krum | +0.0320 | +0.0310 | -0.0405 | 1.000 | 0.0 |
| 10 | 1 | 0 | coordinate-median | +0.0253 | +0.0302 | -0.0414 | 1.000 | 1.0 |
| 10 | 1 | 0 | trimmed-mean | +0.0274 | +0.0386 | -0.0330 | 1.000 | 1.0 |
| 10 | 1 | 2 | fedavg | +0.0392 | +0.1515 | 0.0 | 1.000 | 3.0 |
| 10 | 1 | 2 | multi-krum | +0.0468 | +0.0722 | -0.0793 | 0.948 | 0.467 |
| 10 | 1 | 2 | coordinate-median | +0.0258 | +0.0470 | -0.1045 | 1.000 | 3.0 |
| 10 | 1 | 2 | trimmed-mean | +0.0231 | +0.0542 | -0.0974 | 1.000 | 3.0 |
| 20 | 4 | 0 | fedavg | +0.0638 | +0.1139 | 0.0 | 1.000 | 4.0 |
| 20 | 4 | 0 | multi-krum | +0.0625 | +0.0564 | -0.0575 | 1.000 | 0.0 |
| 20 | 4 | 0 | coordinate-median | +0.0406 | +0.0462 | -0.0677 | 1.000 | 4.0 |
| 20 | 4 | 0 | trimmed-mean | +0.0418 | +0.0646 | -0.0493 | 1.000 | 4.0 |
| 20 | 6 | 2 | fedavg | +0.0681 | +0.3766 | 0.0 | 1.000 | 8.0 |
| 20 | 6 | 2 | multi-krum | +0.0711 | +0.1020 | -0.2746 | 0.857 | 2.0 |
| 20 | 6 | 2 | coordinate-median | +0.0447 | +0.0790 | -0.2976 | 1.000 | 8.0 |
| 20 | 6 | 2 | trimmed-mean | +0.0450 | +0.0842 | -0.2924 | 1.000 | 8.0 |

Observed nuances (not bugs, not claims):

- CM/TM include Byzantine in the computation (Byz included = full F+Sybil) but
  are robust to them in these toy runs; Krum often excludes Byzantine (Byz
  included near 0) but can include some and/or drop honest clients (retention
  <1 under some attacks), e.g. n=10/f=1/Sybil=2 label-flip Krum retention
  0.726/Byz 2.47 and slightly worse than FedAvg (+0.0468 vs +0.0392); n=20/
  f=6/Sybil=2 label-flip Krum retention 0.698/Byz 4.23 and +0.0711 vs FedAvg
  +0.0681. Under sign-flip Krum is closer to FedAvg/robust and often excludes
  Byzantine, with retention 0.857-1.0. These are toy single-round/aggregation
  behaviors, not a ranking guarantee or a BFT claim.
- Under `none`/gaussian/ALIE, CM/TM retain all honest clients and include
  Byzantine in the computation, while Krum selects a subset (retention 0.667-
  0.893, Byz included 0.967-3.0); the deltas are small. The no-attack rows are
  robustness sanity, not a claim that aggregators are equivalent.
- Attack impact is paired per seed against the same aggregator/n/f/Sybil `none`
  cell; it is not an absolute accuracy/robustness metric and has no CI.

Plots: `results_p3_byz/plots/byz_delta_by_aggregator.svg`,
`byz_honest_retention.svg`, `byz_robust_gain.svg`, plus `summary.md`.

## 4. Exact commands / pass-fail

Fast Phase 3 suite (20 tests):

```bash
python3 -m pytest -q tests/test_byz_matrix_p3.py -p no:cacheprovider
# 20 passed (75.76s via `make fed-eval-p3-fast`; 147.67s in an earlier
# run while the full matrix was also running in parallel)
```

Existing fast gates (regression):

```bash
python3 -m pytest -q tests/test_p0_security_wiring.py \
  tests/test_secure_agg.py tests/test_secure_agg_same_state_exact.py \
  tests/test_secure_agg_deterministic.py tests/test_dp_sgd_phase2.py \
  -m "not slow" -p no:cacheprovider
# 36 passed, 2 deselected in 81.25s
```

Runner smoke (12 configs) + plot:

```bash
python3 run_byz_matrix.py --preset smoke --max-configs 12 \
  --outdir /tmp/fed_eval_p3_smoke --parallel 4 --quiet
python3 plot_byz_matrix.py --summary /tmp/fed_eval_p3_smoke/summary.csv \
  --outdir /tmp/fed_eval_p3_smoke/plots
```

Full matrix (final artifact): the command in section 3 (1,440/1,440, 288 cells,
0 failures, 347.0s). Plot regeneration: the command in section 3/plots above.

Failure handling (unsupported combination): the fast test
`test_matrix_runner_records_failure_and_exits_two` injects an impossible
trimmed-mean cell and asserts exit 2 plus the failure in `results.json`; the
CLI manual run previously produced 3 ok/1 failed, exit 2, with the genuine
`trimmed mean requires n >= 2f + 1; got f=4, n=5 (need at least 9)` error.
The final manual impossible-cell check (n=5/f=4/trimmed-mean, 1 seed) also exited 2 with `results.json` failure `ValueError: trimmed mean requires n >= 2f + 1; got f=4, n=5 (need at least 9)` and cell status `failed`; the 20-test suite includes the runner failure/output/plot and full-grid tests.

63 default preservation:

```bash
python3 run_fed_eval.py --dry-run   # 63 configs, F=1/S=0, aggregator None, DP/SecAgg none
python3 -m pytest -q tests/test_byz_matrix_p3.py::test_63_runner_default_grid_dry_run \
  tests/test_byz_matrix_p3.py::test_63_runner_new_flags_and_separation \
  tests/test_byz_matrix_p3.py::test_default_path_matches_pre_phase3_fixture
```

Fast Makefile target:

```bash
make fed-eval-p3-fast   # 20 tests + 12-config smoke + plot
```

CI: `.github/workflows/fed-eval-p3.yml` fast job (20 tests + 12-config
smoke/plot) and a dispatch/weekly slow job (full matrix + plots). The slow job
is not part of the fast gate.

## 5. Claim boundary / what is not claimed

Claimed (with the evidence above): the registry/interface works; attacks apply
to every Byzantine client including Sybil clones; Sybil identities are extra
cloned Byzantine IDs, not replaced honest clients (S=0 vs S=2 preserves nominal
F/honest counts); aggregator correctness/robustness sanity on synthetic/toy
data (FedAvg/weighted, FedNova weights, Multi-Krum n-f/mean with legacy
score-order metadata, CM, TM); the full matrix runs complete and records
failures/exit codes; the 63 default is preserved (dry-run + bitwise tiny
fixture); the CSV schema/plots/workflow/Makefile exist.

Not claimed: BFT proof or accountability; Sybil resistance/identity
verification; any robustness/convergence guarantee beyond the toy runs; CM/TM
handling updates within the honest radius; optimality of Krum/CM/TM; an
adversary-model/proof for ALIE (it is adaptive within a round); statistical
generalization from 5 seeds/tiny models/toy data; real WAN/tokens/latency;
real DP/privacy guarantees (DP/SecAgg are unchanged and off in this matrix);
production deployment; Multi-Krum as BFT; Sybil clones as Sybil resistance.

## 6. Residual risks / limitations

- Toy single-process CPU harness; tiny model/data, 6 rounds, 5 seeds, no CIs,
  no real WAN/tokens or hardware heterogeneity; results are not statistical
  robustness claims.
- Krum/CM/TM are synchronous weight-space toy rules with f<n / f<n/2 /
  n>=2f+1 requirements; they do not handle within-honest-radius updates, and
  the matrix records unsupported combinations rather than falling back to FedAvg.
- Krum's honest retention can be <1 under some attacks and its Byzantine
  inclusion can be >0 under label-flip/Sybil (see nuances); this is observed
  behavior, not a bug fix or a guarantee.
- ALIE is adaptive within a round using honest updates; it is not an
  adversary-model/convergence proof. Gaussian/sign/scale/label-flip are toy
  poisoning rules.
- The runner's paired attack impact needs a `none` cell for the same
  aggregator/n/f/Sybil; the full grid satisfies this, but a custom partial
  preset with no matching `none` cell would leave that cell's impact empty
  (documented, not silently imputed).
- DP/SecAgg are off in the matrix; `dp-sgd`+Sybil/attack and robust+
  SecAgg are guarded and rejected, not tested for production behavior. No DP
  accounting changes or WAN protocol changes were made.
- The full matrix takes ~347s locally with 12 workers; the slow CI job uses
  4 workers and is dispatch/weekly, not on every PR. The fast CI job does not
  run the full matrix.
- The final artifact's recorded git SHA/dirty is the generation-time tree
  (acffbc6/dirty=true). If you need the artifact to cite the final commit SHA,
  commit and rerun `make fed-eval-p3` (the per-run numerics are unchanged by
  documentation/commit-only edits); the committed tree is not pushed/merged.
- Nothing here is a production/deployment, BFT, Sybil-resistance, real WAN, or
  real DP guarantee.
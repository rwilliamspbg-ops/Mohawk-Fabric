# Claim boundary — `experiments/fed_eval` toy harness (Phase 0)

This is the single claim boundary for the toy FedAvg evaluation harness. It is
linked from `P7_SECURE_DP_SYBIL.md`, `P8_SECURITY_WAN.md`,
`P10_DP_ACCOUNTANT_WAN.md`, and `P13_BYZANTINE_SYBIL.md`.

Phase 0 adds tests, a CI gate, and a measured residual bound. Phase 1 adds a
single-process native secure-aggregation **skeleton** (`--secagg-mode=native_secagg`)
with exactness and dropout tests, plus a toy-vs-native benchmark. Phase 2 adds
client-side DP-SGD (`--dp-mode=dp-sgd`): per-example clipping, Gaussian noise on
the clipped sum, and an integer-order sampled-Gaussian RDP accountant with a
non-accounting legacy update-noise mode. Phase 3 adds the Byzantine/Sybil
evaluation matrix: the `fedavg`/`multi-krum`/`coordinate-median`/`trimmed-mean`
aggregators behind an extensible registry (plus `fednova`), the
`none`/`label-flip`/`scale`/`sign-flip`/`gaussian`/`alie` attacks, separate
`--byzantine-f` and `--sybil-identities` (Sybil = extra cloned Byzantine IDs,
not replaced honest clients), a matrix runner/config/CSV schema/plot script, and
19 fast CPU tests. The 63-run matrix defaults to `dp-mode=none`, `secagg-mode=none`,
F=1, Sybil=0, and no explicit aggregator; new Phase 3 flags are optional and do
not mutate those defaults. None of Phases 0-3 adds production secure aggregation,
a BFT/Sybil-resistance proof, real WAN/DP guarantees, or a product/deployment
claim.

## What this harness is

Toy single-process FedAvg variant simulation: a 2.78M-parameter `TinyCausalLM`,
3–5 in-process clients, centralized epochs, FedAvg/FedProx/SCAFFOLD/FedNova/
Multi-Krum, label-flip/scale/adaptive attacks, Sybil-as-duplicate-shards,
Gaussian update noise, an in-process WAN delay/loss simulation, and an optional
application-level TCP loopback harness. Results are nats/token or MSE on tiny
fixed data; they are not product, deployment, convergence, or robustness claims.

## Claimed by the current gates (verified locally, not proven)

| Claim | Evidence | Command / artifact | Limit |
|---|---|---|---|
| Toy pairwise masks sum to zero exactly and the masked FedAvg average equals the plain average on identical fixed states | `tests/test_secure_agg_same_state_exact.py` for 2/3/4/5 clients; mask sums use `torch.equal`, average uses `atol=1e-6` | `pytest tests/test_secure_agg_same_state_exact.py` | Mask algebra only. Not SMPC, not a privacy/robustness proof. |
| Masks are non-vacuous; the toy construction pairs disjoint clients and leaves an odd-count last client unmasked | `tests/test_p0_security_wiring.py::test_secure_masks_are_non_vacuous`, `::test_toy_mask_pairs_only_and_leaves_last_client_unmasked` | same fast gate | Characterization of the toy path. The last client is not hidden for odd counts. |
| Attacks apply to **every** Byzantine client | `tests/test_p0_security_wiring.py::test_attacks_apply_to_every_byzantine_client` (label-flip/scale × f=1/2/3, 5 clients, 2 rounds) | same fast gate | Harness wiring only. label-flip checks the exact per-(round, client) seed; scale checks that client's pre-aggregation update equals `global + scale*(local-global)`. No robustness guarantee. |
| No-BFT matrix keeps non-Multi-Krum attack rows on FedAvg/FedNova while Multi-Krum stays robust | `tests/test_p0_security_wiring.py::test_no_bft_matrix_smoke` (5 methods × 3 attacks × 1 seed, 15 configs, 0 failures) | same fast gate | Runner smoke, not a security proof. |
| Native skeleton: masked sum equals quantized plain sum mod 2^32 and the decoded mean matches the plaintext mean within `0.5/q_scale` (default `7.63e-6`) for 2/3/4/5/8 clients; transient post-mask dropout aborts and retries; persistent dropout raises `SecAggRoundError` | `tests/test_secagg_native.py`; `results_p1_secagg/benchmark.json` | Protocol logic/arithmetic only. Single process, semi-honest assumption, no malicious-client defense, no DP, no production SecAgg. Native aggregation overhead is ~40-65 ms/round vs ~0.8-1.1 ms toy on a tiny 11.7k-param model (fixed per-pair crypto cost). |
| Bounded full-run secure-vs-plain residual on a fixed tiny config | `tests/test_p0_security_wiring.py::test_secure_vs_plain_full_run_residual_bounded` and `results_p0_secure_residual/residual.json` | `python experiments/fed_eval/measure_secure_residual.py` | Residual includes RNG-stream divergence from mask generation (see below). Bound 2e-2; measured max final 8.07e-3, max round 1.047e-2, round-1 0. Seeds 42/43/44, git `dd639dbc0b492818273eb4ffe71973df54ec9157`, CPU-only torch 2.14.1+cpu, Python 3.12.0, threads=1, `data_limit=256`, 3 clients, 3 rounds. Not bitwise and not a proof. |
| Phase 2 dp-sgd mechanism: per-example L2 clipping, Gaussian noise `sigma*C` on the clipped sum, Poisson sampling, integer-order RDP epsilon/delta; per-client and worst-case values consistent with the accountant | `tests/test_dp_sgd_phase2.py` (16 tests: 14 fast, 2 slow), `bench_dp_modes.py` -> `results_p2_dp_sgd/mode_matrix.json` + `epsilon_table.csv` | Toy single-process, tiny fixed configs. Mechanism-level integer-order RDP under Poisson sampling, FedAvg-only, attack=none, dropout=0, no BFT, reported steps. Not a product/deployment/participation guarantee; excludes SecAgg quantization/dropout/malicious clients; no PLD/fractional-alpha. |
| Phase 2 update-noise regression: legacy non-accounting Gaussian update noise; epsilon None, accountant `none`, per-example clipping false; `--dp-epsilon` is a single-mechanism sigma heuristic | same fast tests; `P10_DP_ACCOUNTANT_WAN.md` for the separate full-batch accountant | Non-accounting only; not formal DP, not composed over rounds/steps, no epsilon guarantee. |
| Phase 2 matrix default: `dp-mode=none` preserves the 63-run baseline; DP rows are labelled and the CSV gains `dp_mode`/`dp_epsilon_mean`/`dp_sigma_mean` only when a DP row is present | matrix runner tests (default none vs dp-sgd vs BFT failure), `results_p2_dp_sgd` | The all-none 63-run artifacts/schema are unchanged; DP runs are separate and not part of the 63 baseline. |

|| Phase 3 attacks apply to **every** Byzantine client, including Sybil clones | `tests/test_byz_matrix_p3.py::test_state_attacks_apply_to_every_byzantine_client_including_sybil` (scale/sign/gaussian/ALIE) and `::test_label_flip_applies_to_every_byzantine_client_including_sybil`; n=6 nominal, F=2, S=2 → 8 participants, Byzantine 0/1/6/7, honest 2/3/4/5, 2 rounds | fast tests | Harness wiring: exact scale/sign transforms, gaussian per-key sigma, ALIE coherent direction, label-flip exact per-(round, client) seed. No robustness guarantee. |
|| Phase 3 Sybil identities are extra cloned Byzantine participants, not replaced honest clients | `::test_sybil_identities_are_extra_not_replacing_honest` (n=5,F=1,S=2 → 7 participants, Byzantine 0/5/6, honest 1-4, roles) and `::test_sybil_zero_vs_two_preserves_nominal_honest_count` (S=0 → 5/1/4; S=2 → 7/3/4, same nominal F/honest) | fast tests | Sybil shards are clones of client 0 appended after nominal 0..4. Not a Sybil-resistance/identity-verification proof. |
|| Phase 3 aggregator correctness/robustness sanity: FedAvg equal/weighted, FedNova requires weights, Multi-Krum selects n-f and averages the retained set (legacy score-order metadata), coordinate median, trimmed mean; synthetic n=20/f=6 robust rules beat FedAvg under scale/sign/gaussian/ALIE | `::test_aggregator_correctness`, `::test_aggregator_robustness_sanity`, `::test_no_vacuous_aggregators_under_strong_attack`, `::test_no_vacuous_attacks_on_baseline` | fast tests | Toy synthetic sanity; CM/TM require f<n/2 or n>=2f+1, Krum f<n; not a proof/robustness guarantee; unsupported combinations fail/record, no silent FedAvg fallback. |
|| Phase 3 63-run default preserved: 63 configs, F=1/S=0, aggregator None, DP/SecAgg none; new flags optional; default path matches the pre-Phase-3 fixture bitwise (val/delta/round metrics incl. Multi-Krum score-order metadata) | `::test_63_runner_default_grid_dry_run`, `::test_63_runner_new_flags_and_separation`, `::test_default_path_matches_pre_phase3_fixture` | fast tests | The fixture is a tiny 2-round config, not the full 63; the full 63 artifact/schema is unchanged. New flags do not mutate defaults. |
|| Phase 3 matrix runner records per-run failures and exits 2, keeps valid cells, and writes `runs.jsonl`/`runs.csv`/`summary.csv`/`results.json`/`matrix_meta.json` with seeds/git/dirty/hardware/config; full preset is 1,440 runs/288 cells with 5 seeds | `::test_matrix_runner_records_failure_and_exits_two`, `::test_matrix_runner_smoke_outputs_and_plot`, `::test_full_preset_grid_config` | fast tests + `results_p3_byz/` | Toy single-process simulation; not a BFT/Sybil proof or deployment. |

## Not claimed — do not cite these as proven

- **Secure aggregation (toy).** The mask path is additive pairwise masks in one
  process. There is no secure multiparty computation, secret sharing, key
  agreement, dropout handling, update verification, or privacy guarantee. For
  odd client counts the toy leaves the last client with an all-zero mask.
- **Secure aggregation (native skeleton).** `native_secagg` implements pairwise
  X25519-derived masks and modular uint32 addition in one process with
  abort-and-retry dropout. It is a protocol skeleton, not a deployed SMPC/SecAgg
  implementation: no real transport, no malicious-client defense, no
  reconstruction, no coordinator-adversary demonstration, and no DP. Flower
  SecAgg+/SecAgg+ integration was evaluated and is blocked (`flwr` 1.47.0 ships
  `SecAggPlusWorkflow`/`secaggplus_mod` but does not wire the workflow into the
  public `ServerApp` API), so `--secagg-mode=flower_secagg` raises
  `NotImplementedError` instead of claiming integration.
- **Differential privacy — update-noise.** Gaussian update noise and the
  `--dp-epsilon` sigma derivation are non-accounting: the metadata reports
  `epsilon=null`, `accountant=none`, and `per_example_clipping=false`. The
  sigma heuristic is a single-mechanism Gaussian approximation for a clipped
  per-client update, not composed over rounds/steps, and is not a DP guarantee.
- **Differential privacy — dp-sgd.** Client-side per-example DP-SGD with an
  integer-order sampled-Gaussian RDP accountant under Poisson sampling is a
  mechanism-level `(epsilon, delta)` claim for the tiny toy configs. It requires
  FedAvg-only, attack=none, dropout=0, no BFT, and the reported step count; it
  does not cover SecAgg quantization/dropout/participation or malicious
  clients, and no PLD/fractional-alpha is implemented. It is not a
  product/deployment/participation-privacy guarantee. `dp_sgd_accountant.py`
  is a separate full-batch, clipped-sum RDP calculation for a different
  mechanism, not the harness's per-example path.
- **BFT / Sybil / robustness.** Multi-Krum, Coordinate Median, and Trimmed Mean
  are synchronous weight-space toy rules on in-process states. Multi-Krum
  requires f < n (the harness uses min(f, n-1)); Coordinate Median/Trimmed Mean
  require f < n/2 / n >= 2f+1 respectively. They are not a BFT proof, do not
  handle updates within the honest radius, and give no robustness/convergence
  guarantee. The five poisoning attacks (`label-flip`/`scale`/`sign-flip`/
  `gaussian`/`alie`) are toy rules; ALIE is adaptive within a round using honest
  updates but is not an adversary-model/proof. Sybil identities are extra cloned
  Byzantine IDs appended after the nominal clients (counted in the Byzantine set,
  not honest); there is no identity verification, Sybil-resistance proof, or
  guarantee against sybil-tolerant collusion. The matrix is a simulation, not a
  production deployment or real WAN/DP claim.
- **Real WAN.** The default WAN layer is an in-process delay/loss simulation.
  `wan_fl.py` is a real TCP loopback, and `cross_wan_onstart.py` has a real
  cross-host run, but neither is a production network claim. `--loss-prob` is
  application-message loss, not IP-level packet loss (TCP would retransmit).
- **Product / deployment / convergence / robustness.** No product claim, no
  federated deployment, no convergence guarantee, no robustness guarantee under
  arbitrary clients or network conditions.

## Why the full-run residual is not ~0

Round 1 is bit-identical between plain and secure runs (0.0 in the artifact).
From round 2 the residual grows (measured 4.0e-3 to 1.0e-2 per round, 5.1e-4
to 8.1e-3 final) because `secure_agg_masks` calls `torch.randn` from the global
RNG with no dedicated generator: the mask draw consumes RNG state and changes
later batch order/initialization draws, and the masked average also differs by
float32 summation order. The same-state test fixes the inputs and isolates mask
algebra, where mask sums are bitwise zero and the average matches to `1e-6`.
Giving mask generation its own seeded generator would be a harness change
outside Phase 0; until then the full-run bound is a regression guard, not a
bit-equality claim.

## Gates

Fast CPU gate (CI and local; no GPU, no full 63-run matrix):

```bash
python -m pytest -q \
  experiments/fed_eval/tests/test_secure_agg.py \
  experiments/fed_eval/tests/test_secure_agg_same_state_exact.py \
  experiments/fed_eval/tests/test_secure_agg_deterministic.py \
  experiments/fed_eval/tests/test_p0_security_wiring.py \
  experiments/fed_eval/tests/test_secagg_native.py
python -m pytest -q experiments/fed_eval/tests/test_dp_sgd_phase2.py -m "not slow"
python experiments/fed_eval/measure_secure_residual.py
python experiments/fed_eval/bench_secagg_modes.py   # writes results_p1_secagg/benchmark.json
```

Phase 2 DP slow/utility gate (not part of the fast gate):

```bash
python -m pytest -q experiments/fed_eval/tests/test_dp_sgd_phase2.py -m slow
python experiments/fed_eval/bench_dp_modes.py --outdir experiments/fed_eval/results_p2_dp_sgd
```

Slow/full harness invariants (not part of the fast gate):

```bash
python -m pytest -q experiments/fed_eval/tests/test_p0_invariants.py
```

CI: `.github/workflows/fed-eval-p0.yml` (ubuntu-latest, Python 3.12, CPU torch,
installs torch/pytest, runs the fast gate, regenerates and uploads the residual
artifact). `make fed-eval-fast` is the local equivalent. Phase 3 CI:
`.github/workflows/fed-eval-p3.yml` fast job (19 tests + 12-config smoke/plot)
and a dispatch/weekly slow job (full 1,440-run matrix + plots);
`make fed-eval-p3-fast` / `make fed-eval-p3` are the local equivalents.

## Reproduction metadata for the residual artifact

- Seeds: 42, 43, 44.
- Git: `dd639dbc0b492818273eb4ffe71973df54ec9157` on branch
  `experiment/fed-eval-secure-dp-sybil`; working tree clean at measurement.
- Hardware: Windows 11, AMD64 family 26 model 96 (Ryzen AI 7 350 class),
  torch 2.14.1+cpu, Python 3.12.0, `threads=1`, CPU-only, no CUDA.
- Fixed config: 3 clients, 3 rounds, `data_limit=256`, `d_model=32`,
  `n_layers=1`, `seq_len=32`, `lr=0.01`, `weight_decay=0`, `batch_size=16`,
  `alpha=1.0`, FedAvg/no attack, 1 centralized epoch.
- Artifact: `experiments/fed_eval/results_p0_secure_residual/residual.json`.

## Phase 2 DP artifact metadata

- Benchmark: `experiments/fed_eval/results_p2_dp_sgd/mode_matrix.json` and
  `epsilon_table.csv` (7 modes: none, update-noise sigma 0.5, dp-sgd sigma
  1.0/0.5/epsilon 3.0, and dp-sgd sigma 1.0 with toy/native SecAgg).
- Git: `9aef139989577276037944965814ec130a798433` on branch
  `experiment/fed-eval-secure-dp-sybil`; working tree clean at benchmark
  measurement.
- Hardware: Windows 11, AMD64 Family 26 Model 96 (Ryzen AI 7 350 class),
  CPU-only, torch 2.14.1+cpu, Python 3.12.0, threads 1.
- Seeds/config: seed 42; 3 clients, 6 rounds, `data_limit=256`, batch 16,
  small `TinyCausalLM` (d_model 32, 1 layer, 2 heads, ffn 64, seq_len 32),
  lr 0.01, wd 0, central/local epochs 1, threads 1, CPU; dp-sgd rows use
  clip 1.0 and the per-row sigma/solved sigma.
- Status: toy single-process simulation; not a product/deployment claim.


## Phase 3 matrix artifact metadata

- Preset: `experiments/fed_eval/byz_matrix.json` → `full`: `n_clients` {10,20},
  `byzantine_f` {10:[1,2,3], 20:[1,4,6]}, `sybil_identities` {0,2},
  aggregators {fedavg, multi-krum, coordinate-median, trimmed-mean}, attacks
  {none, label-flip, scale, sign-flip, gaussian, alie}, seeds {42,43,44,45,46};
  1,440 runs / 288 cells. Template: method fedavg, 6 rounds, 1 central/local epoch,
  batch 32, lr 0.01, seq_len 48, d_model 48, 1 layer, 4 heads, ffn 96,
  data_limit 256, threads 1, device cpu, secagg none, dp none.
- Artifact: `experiments/fed_eval/results_p3_byz/` (`runs.jsonl` full per-run
  results/provenance, `runs.csv`, `summary.csv`, `results.json`,
  `matrix_meta.json`, `plots/*.svg`, `summary.md`).
- Seeds: 42-46. Git: the run-recorded SHA/dirty status is in
  `matrix_meta.json` and every `runs.jsonl` provenance; the final code commit is
  recorded there at generation time (do not cite a stale SHA from an earlier run).
- Hardware: Windows 11 AMD64, torch 2.14.1+cpu, Python 3.14.8, threads=1 per
  config, CPU-only, no CUDA.
- Status: toy single-process simulation; full matrix 1,440/1,440 runs ok, 288
  cells, 0 failures in the final artifact. Not a BFT/Sybil-resistance/
  production/WAN/DP guarantee or robustness proof.

## Rule for future numbers

Any new result must state seeds, git SHA (or dirty status), hardware tag, torch
/Python versions, config, and whether it is a toy simulation. Do not describe
the toy mask path as secure aggregation, the epsilon approximation as a DP
guarantee, Multi-Krum as BFT, or the WAN simulation as a real network. For DP:
`update-noise` epsilon is None and is non-accounting; `dp-sgd` epsilon is a
mechanism-level integer-order RDP value under the stated sampling/FedAvg/
no-dropout assumptions, not a product/deployment/participation-privacy
guarantee.

Phase 3 matrix note: the full grid is a toy single-process aggregation/robustness
sanity matrix, not a BFT/Sybil-resistance/robustness/production/WAN/DP guarantee.
Coordinate Median/Trimmed Mean require f<n/2 / n>=2f+1; Multi-Krum requires
f<n; failures are recorded rather than silently fallen back to FedAvg. ALIE is
adaptive within a round, not an adversary-model/convergence proof. Sybil
identities are extra cloned Byzantine IDs, not identity verification or Sybil
resistance. See `P13_BYZANTINE_SYBIL.md` and `results_p3_byz/`.

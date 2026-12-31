# Claim boundary — `experiments/fed_eval` toy harness (Phase 0)

This is the single claim boundary for the toy FedAvg evaluation harness. It is
linked from `P7_SECURE_DP_SYBIL.md`, `P8_SECURITY_WAN.md`, and
`P10_DP_ACCOUNTANT_WAN.md`.

Phase 0 adds tests, a CI gate, and a measured residual bound. Phase 1 adds a
single-process native secure-aggregation **skeleton** (`--secagg-mode=native_secagg`)
with exactness and dropout tests, plus a toy-vs-native benchmark. Neither adds
production secure aggregation, DP-SGD/privacy accounting, new aggregators, or WAN
protocol changes.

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
- **Differential privacy.** Gaussian update noise and the
  `--dp-epsilon` sigma derivation are a Gaussian-mechanism approximation for a
  clipped per-client update, with no clipping/sampling/privacy amplification or
  maintained accountant. `dp_sgd_accountant.py` is a separate full-batch,
  clipped-sum RDP calculation for a different mechanism, not the harness's
  update noise. Neither is a formal DP guarantee.
- **BFT / Sybil.** Multi-Krum is synchronous weight-space Krum with f=1 in this
  harness; it is not a full BFT proof or accountability mechanism. Sybil is
  represented by duplicate shards counted as Byzantine clients; there is no Sybil
  resistance proof or identity verification.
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
python experiments/fed_eval/measure_secure_residual.py
python experiments/fed_eval/bench_secagg_modes.py   # writes results_p1_secagg/benchmark.json
```

Slow/full harness invariants (not part of the fast gate):

```bash
python -m pytest -q experiments/fed_eval/tests/test_p0_invariants.py
```

CI: `.github/workflows/fed-eval-p0.yml` (ubuntu-latest, Python 3.12, CPU torch,
installs torch/pytest, runs the fast gate, regenerates and uploads the residual
artifact). `make fed-eval-fast` is the local equivalent.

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

## Rule for future numbers

Any new result must state seeds, git SHA (or dirty status), hardware tag, torch
/Python versions, config, and whether it is a toy simulation. Do not describe
the toy mask path as secure aggregation, the epsilon approximation as a DP
guarantee, Multi-Krum as BFT, or the WAN simulation as a real network.
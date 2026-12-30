# P0: harness invariants

## Result

`python -m pytest -q experiments/fed_eval/tests/test_p0_invariants.py`

7/7 pass on the fixed harness (CPU, tiny model, 900-window limit for equal-shard tests):

1. FedProx μ=0 == FedAvg
2. SCAFFOLD zero controls / 1 round == FedAvg
3. Multi-Krum f=0 == FedAvg
4. FedNova equal shards == FedAvg
5. SCAFFOLD IID/equal shards, 10 rounds, within 0.5 nats/token of FedAvg
6. Multi-Krum selects the 3 honest synthetic clients over 1 outlier
7. Same seed/config is deterministic

## Bug fixed

The original SCAFFOLD updated control variates **after each client**, inside the client loop. The updated controls were then used by the remaining clients in the same round, so a 1-round SCAFFOLD run with zero initial controls did not match FedAvg (2.9057 vs 2.6651 nats/token).

Fix: update all client controls and the global control once per round, after every client has trained and before aggregation (`experiments/fed_eval/fed_eval.py`).

## Regression run

The 9 SCAFFOLD configs (none/label-flip/scale × seeds 42/43/44) were rerun on an RTX 4090 with the fixed harness. Results replace the old rows in `results_63/`; `run_scaffold_fixed.log` is retained.

| SCAFFOLD attack | mean Δ | std |
|---|---:|---:|
| none | +1.1399 | 0.0186 |
| label-flip | +1.5471 | 0.2877 |
| scale | +1.7361 | 0.1196 |

These are still far worse than FedAvg/FedNova in this toy harness. P0 verifies the control-update invariant; it does not make SCAFFOLD competitive. The non-IID/scale behavior remains a P1 investigation (control sign/scale, implementation scope, or genuine toy-model behavior).
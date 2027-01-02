# WAN FL Beta / 35%-BFT test results — 2027-01-02

Scope: FL Beta 2D acceptance plus a controlled WAN/BFT matrix on one host.
The WAN/BFT run uses `run_wan_bft.py` with 20 clients, f=7 (35.0%), sybil=0,
4 aggregators, 6 attacks, 3 seeds, 5 rounds. It is an application-level
controlled-link simulation (30 ms RTT, 1% frame loss, TCP loopback, 21
processes: 1 coordinator + 20 clients). It is **not** a multi-region or
production WAN/BFT run.

Real HF/PEFT Llama FL Beta gate: not run on this host. The local environment
lacks `transformers`/`peft` and a llama build; the 2D harness was used for the
FL Beta regression. See `results_fl_beta_2d_20270102/SUMMARY.json`.

## 1. FL Beta 2D acceptance

`python3 scripts/fl_beta_acceptance.py --keep-logs`

- Result: **PASS 14/14**, 0 failed, 2 notes, exit 0.
- Log: `results_fl_beta_2d_20270102/fl_beta_2d.log`.

## 2. WAN/BFT 35% matrix

Command:

```bash
python3 experiments/fed_eval/run_wan_bft.py \
  --outdir experiments/fed_eval/results_wan35_20270102_final \
  --clients 20 --rounds 5 --f-values 7 --sybil-values 0 \
  --attacks none label-flip scale sign-flip gaussian alie \
  --aggregators fedavg multi-krum coordinate-median trimmed-mean \
  --seeds 42 43 44 --latency-ms 30 --loss-prob 0.01 \
  --ack-timeout 10 --retries 5
```

- Configs: 24 aggregator/attack cells × 3 seeds = **72**.
- Result: **72/72 OK**, 0 failed after one flaky
  `trimmed-mean f=7 gaussian seed=43` retry (transient ack timeout; rerun with
  ack-timeout 10/retries 5). The failed attempt is not in the final set.
- `results.json`, `summary.csv`, `runs.jsonl`, per-run logs: see
  `results_wan35_20270102_final/`.
- `topology.json` corrected to actual 21 processes; harness default text said
  9/8 and was stale.

### 35% result table

Final MSE mean across seeds; `Δ` is mean `attack_delta_vs_none` versus the
none baseline for the same aggregator/seed. `Byz` is selected Byzantine count;
`Honest` is selected honest fraction. For coordinate-median/trimmed-mean the
aggregator deliberately uses all 20 clients, so `Byz=7` is expected; robustness
comes from the statistic, not client exclusion. MultiKrum selects 13 clients.

| Aggregator | Attack | Final MSE | Δ vs none | Byz | Honest |
|---|---|---:|---:|---:|---:|
| fedavg | none | 37.3964 | — | 7 | 1.000 |
| fedavg | label-flip | 39.7242 | +2.3278 | 7 | 1.000 |
| fedavg | scale | 23.4676 | -13.9287 | 7 | 1.000 |
| fedavg | sign-flip | 14.9302 | -22.4662 | 7 | 1.000 |
| fedavg | gaussian | 37.3958 | -0.0006 | 7 | 1.000 |
| fedavg | alie | 37.7759 | +0.3795 | 7 | 1.000 |
| multi-krum | none | 40.4718 | — | 4 | 0.692 |
| multi-krum | label-flip | 40.1061 | -0.3657 | 4 | 0.692 |
| multi-krum | scale | 37.3559 | -3.1159 | 0 | 1.000 |
| multi-krum | sign-flip | 37.5811 | -2.8907 | 0 | 1.000 |
| multi-krum | gaussian | 40.4710 | -0.0008 | 4 | 0.692 |
| multi-krum | alie | 40.4975 | +0.0257 | 4 | 0.692 |
| coordinate-median | none | 38.5197 | — | 7 | 1.000 |
| coordinate-median | label-flip | 40.8584 | +2.3386 | 7 | 1.000 |
| coordinate-median | scale | 32.8991 | -5.6207 | 7 | 1.000 |
| coordinate-median | sign-flip | 34.4922 | -4.0275 | 7 | 1.000 |
| coordinate-median | gaussian | 38.5278 | +0.0081 | 7 | 1.000 |
| coordinate-median | alie | 38.9169 | +0.3972 | 7 | 1.000 |
| trimmed-mean | none | 38.4259 | — | 7 | 1.000 |
| trimmed-mean | label-flip | 40.7420 | +2.3161 | 7 | 1.000 |
| trimmed-mean | scale | 32.7203 | -5.7055 | 7 | 1.000 |
| trimmed-mean | sign-flip | 33.1328 | -5.2931 | 7 | 1.000 |
| trimmed-mean | gaussian | 38.4229 | -0.0030 | 7 | 1.000 |
| trimmed-mean | alie | 38.8293 | +0.4035 | 7 | 1.000 |

BFT read-out at 35%:

- MultiKrum at f=7 is outside its f<n/3 guarantee (7/20 = 35% > 33.3%).
  It selects 13 of 20 and leaves 4 Byzantine in for none/label-flip/gaussian/
  alie; for scale/sign-flip it happens to select 0 Byzantine and 13 honest.
- Coordinate-median and trimmed-mean use all clients and are robust statistics,
  but label-flip still raises final MSE by ~2.32–2.34 in this 5-round run.
- fedavg is the vulnerable baseline: label-flip +2.328, ALIE +0.380.
- gaussian is ~neutral for every aggregator.
- scale/sign-flip have negative deltas for every aggregator. That is a training/
  attack-dynamics artifact in the 5-round toy setup, not a claim that scaling or
  sign-flipping updates improves accuracy.

## 3. Convergence test (8 rounds, lr 0.001, no loss)

The 5-round matrix above is too short to call converged; its curves rise
around round 3 at lr=0.01. A focused 8-round convergence run uses lr=0.001
and 0% frame loss, same 20 clients/f=7/sybil=0 and same aggregators/attacks,
42 only:

```bash
python3 experiments/fed_eval/run_wan_bft.py \
  --outdir experiments/fed_eval/results_wan35_convergence8_noloss_20270102 \
  --clients 20 --rounds 8 --f-values 7 --sybil-values 0 \
  --attacks none label-flip \
  --aggregators fedavg multi-krum coordinate-median trimmed-mean \
  --seeds 42 --latency-ms 30 --loss-prob 0 --lr 0.001 \
  --ack-timeout 10 --retries 3
```

Result: **8/8 OK**. Final MSE and per-round curves (rounded):

| Aggregator | Attack | Final MSE | Round MSE curve |
|---|---|---:|---|
| fedavg | none | 18.6109 | 31.98, 29.92, 27.86, 25.95, 24.01, 22.03, 20.22, 18.61 |
| fedavg | label-flip | 20.7037 | 32.17, 30.42, 28.71, 27.07, 25.47, 23.74, 22.16, 20.70 |
| multi-krum | none | 19.4217 | 32.12, 30.22, 28.20, 26.38, 24.56, 22.72, 21.00, 19.42 |
| multi-krum | label-flip | 20.1416 | 32.17, 30.39, 28.53, 26.87, 25.08, 23.29, 21.68, 20.14 |
| coordinate-median | none | 18.9277 | 32.04, 30.02, 28.04, 26.15, 24.25, 22.32, 20.53, 18.93 |
| coordinate-median | label-flip | 20.7851 | 32.21, 30.46, 28.77, 27.15, 25.54, 23.84, 22.23, 20.79 |
| trimmed-mean | none | 18.9244 | 32.04, 30.01, 28.03, 26.14, 24.24, 22.31, 20.52, 18.92 |
| trimmed-mean | label-flip | 20.7864 | 32.21, 30.47, 28.77, 27.15, 25.55, 23.84, 22.23, 20.79 |

Monotonic convergence for all eight runs. Label-flip delta at round 8:

- fedavg: +2.0928
- coordinate-median: +1.8574
- trimmed-mean: +1.8620
- multi-krum: +0.7199

This is the cleaner convergence/BFT comparison; the 5-round matrix is the
broader 72-config coverage.

## 4. Throughput / link

From the 72-run set: 360 per-round observations.

- mean per-round `throughput_mbps`: **3.272**; p95 **4.478**.
- mean wall time per run: **26.7 s**; min 15.2 s; max 39.6 s.
- link: 16,634 sent frames, 147 dropped (~0.88%); retries/ack-timeout
  counters are nonzero (mean ~2 retries, ~14-20 ack timeouts per run) because
  the harness's stop-and-wait link is flaky under 20 clients; every final run
  still succeeded, and the one config needing a rerun is documented above.
- The 8-round convergence run (no loss) is stable; per-round link is the same
  application-frame/ACK model with no loss.

## 5. Artifacts / verification

- `results_fl_beta_2d_20270102/SUMMARY.json`, `fl_beta_2d.log`
- `results_wan35_20270102_final/{results.json,summary.csv,runs.jsonl,runs/,
  matrix_meta.json,topology.json}` — 72/72
- `results_wan35_convergence8_noloss_20270102/` — 8/8
- `SHA256SUMS` covers the committed result files.

Not verified: real multi-region WAN, production BFT implementation, real HF/
PEFT Llama FL Beta gate, and any claim from the 5-round toy curves that training
is converged.
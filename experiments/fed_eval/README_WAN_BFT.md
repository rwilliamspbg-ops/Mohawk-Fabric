# Controlled WAN/BFT harness

`wan_bft_harness.py` runs one coordinator and eight clients as real processes over
TCP. `run_wan_bft.py` generates the matrix, starts the processes, collects per-run JSON
and logs, and writes `summary.csv`, `results.json`, `topology.json`, and
`matrix_meta.json`.

This is a **controlled multi-node WAN approximation** on one host:

- real TCP between processes;
- application-level latency and message/ACK loss via `wan_netem.Link` (stop-and-wait
  with retries), not a physical WAN or `tc`/netem on a real interface;
- 8 nominal clients; Byzantine clients are the first `f` (default f ∈ {1,2});
- Sybil identities are cloned Byzantine updates appended by the coordinator
  (Sybil 0 or 2), so participants are 8 or 10;
- Phase 3 aggregators: FedAvg, Multi-Krum, Coordinate Median, Trimmed Mean;
- Phase 3 attacks: none, label-flip, scale, sign-flip, Gaussian, ALIE.

The coordinator applies update-space attacks (scale/sign-flip/gaussian/ALIE) to Byzantine
deltas; Byzantine clients also apply label-flip data poisoning. Sybil clones are copies
of Byzantine states. This is a reproducible simulation of Byzantine behavior, not an
autonomous adversary implementation.

## Run

From the repository root (or with the repository on `PYTHONPATH`):

```bash
python3 experiments/fed_eval/run_wan_bft.py \
  --outdir verification/mohawk-wan-bft-verification-YYYYMMDD-HHMMSS \
  --rounds 3 --seeds 42 43 44 \
  --aggregators fedavg multi-krum coordinate-median trimmed-mean \
  --f-values 1 2 --sybil-values 0 2 \
  --attacks none label-flip scale sign-flip gaussian alie \
  --retries 3
```

Defaults are 8 clients, 32-dim input, 256 samples/client, 5 local steps, lr 0.01,
30 ms one-way latency, 1% frame/ACK loss, and 96 runs per aggregator/f/Sybil/attack
cell across three seeds (288 total). A quick smoke:

```bash
python3 experiments/fed_eval/run_wan_bft.py \
  --outdir /tmp/wan-smoke --rounds 2 --seeds 42 \
  --aggregators fedavg multi-krum coordinate-median trimmed-mean \
  --f-values 1 2 --sybil-values 0 2 --attacks none scale
```

## Outputs

- `runs.jsonl` — one record per attempt/config, including full server/client JSON and
  per-round selection/retention/link stats.
- `summary.csv` — one row per aggregator/f/Sybil/attack cell, with final MSE, Byzantine
  inclusion, honest participation, round time, frame/retry/loss counts, and paired
  attack delta versus the same cell's `none` run.
- `results.json` — full records and summary.
- `topology.json`, `matrix_meta.json` — topology, matrix, environment, git SHA.
- `runs/<run_id>/server.log`, `client_<id>.log`, `server/server.json`,
  `clients/client_<id>.json` — full transcripts and per-client link stats.

Retries are recorded via `attempts`; a config is `ok` only when an attempt completes
with a finite final MSE and all client/server processes exit zero.

## Claim boundary

Controlled approximation, one host, nine processes, application-layer latency/loss.
Not a multi-region production BFT study, not a formal security proof, not a full WAN
resilience or scale benchmark. See `verification/wan_bft_plan.md` and the final
`CLAIM_BOUNDARY.md` in the evidence package.
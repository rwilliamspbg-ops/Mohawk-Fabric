# Fresh FL GPU sweep — budget ledger

Hard cap: **$10.00** total account spend for the test. Target for the fresh sweep: **< $3.00**. Stop/destroy if projected spend approaches $8.00.

## Fresh instance

| Field | Value |
|---|---|
| Instance ID | 69427342 |
| Contract | 69427342 |
| Label | fl_sweep_20270101T175305Z |
| Offer | RTX 4070, 12282 MiB, 16 effective CPU cores, 100 GB disk, UK |
| GPU rate (`dph_total`) | $0.121111111/h |
| Start (UTC) | 2027-01-01T17:53:06Z |
| Stop (UTC) | 2027-01-01T19:15:25Z |
| Duration | 1.372 h |
| SSH | ssh4.vast.ai:34524 |
| Purpose | larger-model FL sweep, throughput, full BFT/Sybil matrix, security tests |

## Prior instances (stopped, not part of fresh sweep)

| Instance | GPU | State at handoff | Rate | Prior accrued (invoice) |
|---|---|---:|---:|---:|
| 69375034 | RTX 3090 24 GB | stopped | $0.267037/h | $1.855 invoice rows (GPU $0.910, storage $0.790, egress $0.155) |
| 69407224 | RTX 4070 Ti 12 GB | stopped | $0.149630/h | $0.360 invoice rows (GPU $0.279, storage $0.078, egress $0.003) |

These were stopped to stop accrual before the fresh FL setup. Their data was not needed for the FL sweep.

## Fresh-run accounting

- Start: 2027-01-01T17:53:06Z.
- Current rate: $0.121111/h GPU + storage/egress; final invoice rows for 69427342: GPU 1.353 h × $0.0933 = $0.126; storage 1.371 h × $0.0278 = $0.038; download $0.024; total **$0.188**.
- Actual duration: 1.372 h; total fresh invoice $0.188.
- At $0.121/h, 1.5 h is ≈ $0.18 plus storage/download; comfortably under the $3 target.
- Stop/destroy after copying artifacts; record final `stop` UTC and actual invoice rows for 69427342.
- Account balance before fresh setup: $9.88 credit; hard cap remains $10.00 total account spend. Prior invoice totals are historical; this ledger isolates the fresh sweep.

## Finalization checklist

1. Copy all `results.json`, per-config JSON, `summary.csv`, logs, and this ledger locally.
2. Run `sha256sum` over copied artifacts; record in `SHA256SUMS`.
3. `vastai stop instance 69427342`, then `vastai destroy instance 69427342` (or stop if destroy is unavailable). Done: instance 69427342 destroyed; `show instances` returns 0.
4. Verify `show instances` has 0 running instances. Done: empty list.
5. Record final stop UTC, actual fresh-run cost from `show invoices`, and remaining budget. Done: stop 2027-01-01T19:15:25Z; fresh invoice $0.188; account credit $9.67.
6. Do not leave a throwaway SSH key or instance running.
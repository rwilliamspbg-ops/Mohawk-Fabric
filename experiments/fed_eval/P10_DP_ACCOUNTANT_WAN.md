# P10: formal DP accountant and real TCP WAN harness

## Formal DP accounting

`experiments/fed_eval/dp_sgd_accountant.py` runs a **full-batch, clipped-sum DP-SGD** on a tiny linear model: per-example gradients are clipped to `C=1`, summed, Gaussian-noised, and applied. The RDP accountant computes epsilon from the Gaussian mechanism:

`RDP(alpha) = steps * alpha / (2 * sigma^2)`, converted to `(epsilon, delta)` with `delta=1e-5`.

Config: 512 full batch, clip 1.0, 150 steps, lr 1.0, single seed/noise draw per sigma, 512 rows, dim 8. Plain MSE 0.009016.

| sigma | epsilon (delta 1e-5) | DP MSE |
|---:|---:|---:|
| 2 | 49.013 | 0.009200 |
| 5 | 17.513 | 0.010022 |
| 10 | 8.779 | 0.012217 |
| 20 | 3.154 | 0.025986 |

This is a formal RDP account for the mechanism actually run: Gaussian mechanism on the clipped sum, **no minibatch sampling/privacy amplification**, full batch. It is not the harness's per-parameter update noise and is not a full DP-SGD-with-sampling guarantee. It shows a clean epsilon/MSE tradeoff for the simple mechanism; it does not license a product FL claim.

## Real TCP WAN harness

`experiments/fed_eval/wan_fl.py` uses actual TCP sockets and length-prefixed pickle messages: a server broadcasts the global model, three clients train local linear models on deterministic shards, send updates back, and the server averages. No in-process sleep-based WAN. It supports remote `--server-host`/port, so the same code can run across hosts.

Final local run: 3 clients, 20 rounds, dim 64, 200 samples/client, lr 0.1, 5 local steps, batch 64. Server total 0.200 s, 113,040 bytes, final held-out MSE 0.01383; clients' local MSE 0.0088–0.0115. Mean per-round 9.9 ms, mean throughput 5.6 MB/s (113,040 bytes / total). First round 40 ms / 1.12 MB/s, last round 7.1 ms / 6.41 MB/s.

This is a **real TCP loopback**, not a cross-host WAN: both endpoints are on `127.0.0.1`.

## Cross-host Vast run (real WAN)

Two reachable Vast hosts were used: server `69160778` on South Korea (host 406325, public `180.189.55.43`) and client `69161997` on Bulgaria (host 4589, public `46.55.161.97`). The server published container port 50051 on host port 57619; the client connected to `180.189.55.43:57619`. The harness is the same `experiments/fed_eval/cross_wan_onstart.py` (length-prefixed pickle TCP messages), with the server on one host and three client processes on the other. The client side runs three workers in one process via `--client-count 3`; the server was configured for `clients=3`. Run: 20 rounds, dim 64, 200 samples/client, lr 0.1, 5 local steps, batch 64.

Server: total 5.9596 s, 113,520 bytes, final held-out MSE 0.013827; mean per-round 0.297 s, 5,676 bytes/round, 0.1527 Mbps. Clients: totals 5.9586–5.9817 s; final local MSE 0.008805, 0.009544, and 0.011504 for client IDs 0–2; per-round 0.296–0.299 s and 953 bytes down/up each. This is a real cross-host TCP path with actual socket bytes; no loss/latency/bandwidth emulation was injected. The earlier loopback numbers remain a separate local check, not the WAN result.

## Claim boundary

Toy DP-SGD linear model and toy TCP FL; no product DP, no formal SMPC/BFT, no real WAN. Next: sampled DP-SGD with a maintained accountant (e.g. RDP/PLD with Poisson sampling), cross-host deployment/port exposure, and a real latency/bandwidth/loss probe.
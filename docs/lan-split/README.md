# Cross-LAN split inference — direct llama.cpp RPC (not the Gateway)

Status: **PASS** on 2026-12-29 (code commit `c64a98c59ebeeb68882b9026356c72a3bdca3920`;
the results JSON's `repo_commit` is that commit). PR #20:
https://github.com/rwilliamspbg-ops/Mohawk-Fabric/pull/20). Coordinator on B (Linux,
10.0.0.29); two `ggml-rpc-server` workers on A/WSL (Windows 10.0.0.87, WSL
Ubuntu) reached through an A-side TCP relay. Machine-readable result:
[`results.json`](results.json); raw logs in [`logs/`](logs/), including
`network.txt` with RTT/topology constraints.

This is a direct llama.cpp tensor split. It does not use the Mohawk Fabric
Gateway, control plane, placement, auth, or failover paths, and it makes no
claim about them.

## Recorded topology

```text
B (Linux, 10.0.0.29)                     A (Windows, 10.0.0.87) / WSL Ubuntu
llama-server coordinator   --rpc 10.0.0.87:5600 --> TCP relay 5600 --> 127.0.0.1:5555
                          --rpc 10.0.0.87:5601 --> TCP relay 5601 --> 127.0.0.1:5556
tensor split 4,3,0: layers 0-3 on one RPC device, 4-6 on the other, 0 local layers
```

- B: 4 cores / 15 GB, llama.cpp 1.1.1-dev build with RPC,
  `stories15M-q4_0.gguf` (19,077,344 bytes; 24,407,712 params; 7 layers; n_ctx 128).
- A: 16 cores / 25 GB, WSL Ubuntu 16 cores / 12 GB, same llama.cpp build/libs and
  model copied to `/home/ryan/llama-build/bin` and
  `/home/ryan/Ghostlink/models/stories15M-q4_0.gguf`.
- Two `ggml-rpc-server` processes in WSL on 127.0.0.1:5555/5556 (`-t 2`).
- A-side Python TCP relay on Windows on 10.0.0.87:5600/5601 forwarding to WSL
  127.0.0.1:5555/5556 (`relay.py`).
- WSL cannot reach B directly in this setup, so the relay is the only A-side
  entry point. B↔A ICMP RTT: min 11 ms, avg 19 ms (max 115 ms under load).

Why 5600/5601 instead of 5555/5556: Windows cannot bind 10.0.0.87:5555/5556
while WSL holds 127.0.0.1:5555/5556 in mirrored mode (WinError 10013); the
relay listens on 5600/5601 and forwards to the WSL loopback ports. A WSL-side
0.0.0.0 relay was not reachable from B in this setup, so the relay is on the
Windows/A side, as specified.

## Result

| Check | Result |
| --- | --- |
| HTTP 200, non-empty chat content | PASS |
| Coordinator layer assignments | RPC0=4 (layers 0-3), RPC1=3 (layers 4-6) |
| Both relay endpoints model+KV buffers | 5600: 2.14 MiB model / 1.12 MiB KV; 5601: 10.41 / 0.56 |
| Content == full-model baseline | PASS (identical text) |
| LAN latency (median of 3 after warm-up) | 1585 ms, TTFT 83 ms, 10.09 tok/s |
| Full-model baseline on B | 26.1 ms, 612.81 tok/s |
| Loopback split control (local workers) | 44.8 ms, 357.53 tok/s |
| Blockers | none |

The cross-LAN split is correct but ~61x the full-model baseline and ~35x the
loopback split for this 24M-param/7-layer model. The measured B↔A RTT
(11-19 ms) dominates: the tiny model does not amortize per-token RPC round
trips. This is a correctness/topology result, not a throughput claim; a larger
model would amortize the fixed RTT but was not measured here.

Log quirk: this llama.cpp build repeats the `RPC0` bracket label for both relay
endpoints in buffer lines, while layer lines use RPC0/RPC1. The harness keys
buffers by endpoint and requires two distinct layer-bearing devices, so it does
not assert a specific endpoint-to-RPC-number mapping. Both endpoints served
model/KV buffers and both RPC devices received layers.

## Reproduce

1. On B, use a llama.cpp build with RPC (`llama-server` and `ggml-rpc-server` from
   the same build) and place the GGUF.
2. In WSL on A, copy the same build/binaries/libs and model, then start two
   workers (example paths; adjust as needed):

   ```bash
   cd /home/ryan/llama-build/bin
   LD_LIBRARY_PATH=. ./ggml-rpc-server -H 127.0.0.1 -p 5555 -t 2
   LD_LIBRARY_PATH=. ./ggml-rpc-server -H 127.0.0.1 -p 5556 -t 2
   ```

   The RPC server is told the coordinator's model path and loads it locally, so
   the model must exist at that same path in WSL.
3. On A (Windows), start the A-side relay:

   ```powershell
   pythonrelay.py 0.0.0.0 5600 127.0.0.1 5555 relay-5600.log
   pythonrelay.py 0.0.0.0 5601 127.0.0.1 5556 relay-5601.log
   ```

   (`relay.py` in this directory; run with `python3 relay.py ...`.)
4. On B, run the harness (the remote workers are external; do not pass
   `--rpc-ports` with local workers):

   ```bash
   python3 scripts/two_node_lan.py \
     --model ~/Ghostlink/models/stories15M-q4_0.gguf \
     --llama-server ~/.local/llama/src/build/bin/llama-server \
     --rpc-server ~/.local/llama/src/build/bin/ggml-rpc-server \
     --tensor-split 4,3,0 --ctx-size 128 \
     --coordinator-host 10.0.0.29 \
     --rpc-host 10.0.0.87 --rpc-ports 5600,5601 \
     --compare-baseline --loopback-control --trials 3 \
     --require-non-loopback \
     --log-dir /tmp/mf-lan-logs --json-out /tmp/mf-lan-results.json
   ```

   For a loopback-only run, omit `--rpc-host/--rpc-ports` (or use
   `--rpc-host 127.0.0.1` without `--rpc-ports`) and pass `--rpc-server`; the
   harness then spawns local workers.

The harness exits 0 only if both endpoints have model/KV buffers, two devices
have layers, the content matches the baseline when `--compare-baseline` is
used, and every requested run passes. Exit 2 = setup/topology error; exit 3 =
correctness/evidence failure. It never reports PASS with missing layers,
missing buffers, or a content mismatch.

## Limitations

- Direct llama.cpp RPC only; no Gateway/control plane/auth/failover/placement.
- CPU-only, 15M model, one prompt, 3 trials, no concurrency/long-run/GPU load.
- Plain TCP relay: no encryption or auth.
- The third `--tensor-split` value is the coordinator's own share; `4,3,0`
  produced 4/3 RPC layers with 0 local layers in this build.
- The repeated `RPC0` bracket label quirk described above.
- The model must be present on the workers at the same path the coordinator uses.
# WAN tunnel / cross-host split-inference results — 2027-01-02

**Result:** both cross-WAN split-inference directions **PASS** with content matching the local full-model baseline.

- Primary (RTX 3090) split through second-host RPC: **PASS**
- Second (RTX 4070 Ti) split through primary-host RPC: **PASS**

This is a **controlled multi-node WAN approximation**, not production multi-region inference or a BFT/Sybil claim.

## Hosts / instances

| Role | Vast ID | Host / port | Hostname | GPU | Repo |
|---|---|---|---|---|---|
| Primary | 69483545 | `ssh3.vast.ai:25490` | `98d7c90ef174` | NVIDIA GeForce RTX 3090, 24576 MiB, driver 620.73.04 | `9d53a79ad8c81677d7a3a22b039e75aa8b1be5d2` |
| Second | 69483551 | `ssh5.vast.ai:34622` | `871a288fc947` | NVIDIA GeForce RTX 4070 Ti, 12282 MiB, driver 595.99.02 | `9d53a79ad8c81677d7a3a22b039e75aa8b1be5d2` |

Both hosts: Ubuntu 22.04, llama.cpp `1.1.1-dev` build `13019`, commit `7f6ead10de4fdc3ddd5028db4de6d1dd3d8694b2`, GNU 11.4.0.

Model: `/root/models/stories15M-q4_0.gguf`, SHA256 `66967fbece6dbe97886593fdbb73589584927e29119ec31f08090732d1861739`.

Binary SHA256:

- primary CUDA `llama-server`: `b67e5290c609354ff54a3a29dd1114ed083abbe62a2e41738fe7f114160d02d6`
- primary CUDA `ggml-rpc-server`: `e95182fc863aaad763e583111bb2d47247c6717d5322e72a49e309c217cfc4b9`
- second CPU `llama-server`: `4b0e0ce58c5d1041463283c711a077e093ae3f2da48d0c29fc783522b192ea8c`
- second CPU `ggml-rpc-server`: `a6fbce20b029dc84b34f0dda0f5e105cdca7eb072a7adeefe16099a91b3298ae`

Primary CUDA RPC reported 1 CUDA device (RTX 3090, 24145 MiB visible). Second build was CPU-only (`GGML_CUDA=OFF`, RPC enabled).

## Tunnel topology

The tunnel was established **from the second host to the primary host**, using a persistent SSH process:

```bash
ssh -N -i /root/.ssh/id_ed25519_tunnel -p 25490 \
  -o ExitOnForwardFailure=yes \
  -R 15011:127.0.0.1:50062 -R 15012:127.0.0.1:50063 \
  -L 15031:127.0.0.1:50082 -L 15032:127.0.0.1:50083 \
  root@ssh3.vast.ai
```

Ports:

- `15011`, `15012` bind on the **primary**, forwarded to second RPC 50062/50063 — primary's harness uses these.
- `15031`, `15032` bind on the **second** (`-L`), forwarded to primary RPC 50082/50083 — second's harness uses these.

Port checks before tests:

- Primary: `15011 OPEN`, `15012 OPEN`, `15031 CLOSED`, `15032 CLOSED`.
- Second: `15011 CLOSED`, `15012 CLOSED`, `15031 OPEN`, `15032 OPEN`.

The earlier attempt used `-R 15031/15032` on the second, which bound those ports on the primary instead of the second; that direction failed until the tunnel was replaced with `-L` for second→primary RPC. The corrected tunnel produced both passes.

## Split-inference results

### Primary → second RPC (15011/15012)

- Coordinator: primary, remote RPC `127.0.0.1:15011,15012`
- Tensor split: `1,1,1`
- Layers: RPC0 = layers 0–2, RPC1 = layers 3–4
- Trial latencies: 2012.2 / 2008.6 / 2010.3 ms
- TTFT: 115.1 ms (trial range 113.9–119.4)
- Throughput: 7.96 tok/s (trial range 7.95–7.97)
- Output content matches local full-model baseline: **yes**
- Full-model baseline (local, same host): 6.7 ms, 2401.16 tok/s
- Logs/JSON: `resume_primary_second/`, `resume_primary_second.json`

### Second → primary RPC (15031/15032)

- Coordinator: second, remote RPC `127.0.0.1:15031,15032`
- Tensor split: `1,1,1`
- Layers: RPC0 = layers 0–3, RPC1 = layers 4–6
- Trial latencies: 3695.5 / 3741.4 / 3752.4 ms
- TTFT: 238.6 ms (trial range 220.2–244.2)
- Throughput: 4.28 tok/s (trial range 4.26–4.33)
- Output content matches local full-model baseline: **yes**
- Full-model baseline (local, same host): 29.9 ms, 534.6 tok/s
- Logs/JSON: `resume_second_primary/`, `resume_second_primary.json`

The baselines are local full-model runs on each host; they are **not** WAN or tunnel comparisons. The split latencies include SSH reverse-tunnel/forwarding and RPC overhead, and the small model/context/token budget makes absolute throughput low. The ratios (about 300× on primary, 125× on second) are dominated by the small-model, 16-token, single-prompt test and should not be read as production throughput.

## Exact harness commands

Primary:

```bash
cd /root/Mohawk-Fabric-perf
python3 scripts/two_node_lan.py \
  --model /root/models/stories15M-q4_0.gguf \
  --llama-server /root/llama-src/build/bin/llama-server \
  --rpc-server /root/llama-src/build/bin/ggml-rpc-server \
  --rpc-host 127.0.0.1 --rpc-ports 15011,15012 \
  --tensor-split 1,1,1 --trials 3 --timeout 180 \
  --compare-baseline --keep-logs \
  --log-dir /root/perf-artifacts/wan/resume_primary_second \
  --json-out /root/perf-artifacts/wan/resume_primary_second.json
```

Second:

```bash
cd /root/Mohawk-Fabric-perf
python3 scripts/two_node_lan.py \
  --model /root/models/stories15M-q4_0.gguf \
  --llama-server /root/llama-src2/build-cpu/bin/llama-server \
  --rpc-server /root/llama-src2/build-cpu/bin/ggml-rpc-server \
  --rpc-host 127.0.0.1 --rpc-ports 15031,15032 \
  --tensor-split 1,1,1 --trials 3 --timeout 180 \
  --compare-baseline --keep-logs \
  --log-dir /root/perf-artifacts/wan/resume_second_primary \
  --json-out /root/perf-artifacts/wan/resume_second_primary.json
```

## Limitations / what this does not show

- Single small 15M model, 128-token context, 16-token completions, 3 trials; not a general throughput or convergence benchmark.
- One CUDA primary and one CPU second; RPC placement differs by design.
- SSH tunnel is a lab forward, not production networking; latency/throughput will vary with Vast host, region, packet loss, and RPC behavior.
- No BFT/Sybil matrix, no Byzantine-fault claims, no multi-region production claim. Results are a controlled WAN approximation for split-inference plumbing and baseline behavior.

## Artifacts

`wan_tunnel_results_20270101/` contains both JSON results and retained harness logs. `SHA256SUMS` covers the copied artifacts.
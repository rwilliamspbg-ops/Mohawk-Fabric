# Phase 2.4: single-node vs two-worker RPC split parity (API/output)

Status: implemented and verified. `scripts/two_node_parity_test.py` runs the same
GGUF, prompt, `max_tokens`, and `temperature 0` through (a) the two-worker RPC
split and (b) a single-node no-RPC coordinator using the same llama.cpp build,
then compares model id, content, and usage.

Verified at `d0385ea` on this machine: 9 separate invocations x 3 trials =
**27/27 paired trials identical**, each invocation exit 0 (JSON-backed variance
check: 9/9 with one distinct content, one distinct usage, and one distinct
layer/buffer layout; later re-runs repeated 3/3 with identical output lines).
No variance observed.

This is not part of `make verify` or CI yet (like the Phase 2.1 harness, it
requires a llama.cpp build with RPC support and a GGUF). It does not modify the
shared harness, the Makefile, or any CI workflow.

## What this proves / does not prove

Proves, for the pinned tiny model and workload on one CPU machine over loopback:

- the two-worker RPC split and the single-node no-RPC coordinator return the
  same model id, the same assistant content, and the same token usage;
- the split leg is a real split (layers and buffers on both RPC workers), not a
  silent CPU fallback that would make a PASS meaningless.

Does **not** prove, and this test makes no claim about:

- hardware parity, GPU behavior, LAN/network behavior, or inter-node transport;
- throughput, latency, batch/concurrency behavior, or long-context behavior;
- determinism of the underlying kernels beyond this exact workload;
- failover/crash behavior (that is the Phase 2.2 test).

The workload is intentionally small: 15M-parameter `stories15M-q4_0.gguf`
(7 layers), prompt `Reply with exactly: OK`, `max_tokens 16`, `temperature 0`,
`--ctx-size 128`, `--tensor-split 1,1,1`. The request ends with
`finish_reason: length` on both sides, so the comparison covers 16 generated
tokens and a 34-token prompt (including the chat template). No timing or
throughput data is collected by the test.

## Configurations (exact)

Both legs use the same binary paths, model, and parameters:

| artifact | value |
| --- | --- |
| model | `/home/ryan/Ghostlink/models/stories15M-q4_0.gguf` (19,077,344 bytes, sha256 `66967fbece6dbe97886593fdbb73589584927e29119ec31f08090732d1861739`) |
| llama-server | `/home/ryan/.local/llama/src/build/bin/llama-server` (30,752 bytes, sha256 `561a26b2710d0fe6840d34b1f11e895477438697a4ba2e0c048eeb0977253248`) |
| ggml-rpc-server | `/home/ryan/.local/llama/src/build/bin/ggml-rpc-server` (201,632 bytes, sha256 `444c7c61d9c870745325e0f6705b1842021e02082d9b65f7a9b101a91f4b3922`) |
| build | `1.1.1-dev (build 1, commit 7f6ead1)`; both RPC workers report protocol `11.0.0` |

Split leg, per trial (fresh processes):

```
ggml-rpc-server -H 127.0.0.1 -p P1
ggml-rpc-server -H 127.0.0.1 -p P2
llama-server -m MODEL \
  --rpc 127.0.0.1:P1,127.0.0.1:P2 --tensor-split 1,1,1 \
  --host 127.0.0.1 --port C --ctx-size 128 --seed 0 --verbose
```

Single-node leg, per trial (fresh process):

```
llama-server -m MODEL \
  --host 127.0.0.1 --port S --ctx-size 128 --seed 0 --verbose
```

The single-node command has no `--rpc` and no `--tensor-split`, so all layers
stay local. Both legs receive an identical payload: the model id reported by
that server's `/v1/models`, `messages: [{"role":"user","content":"Reply with
exactly: OK"}]`, `max_tokens: 16`, `temperature: 0.0`. `--seed 0` is passed to
both servers; with `temperature 0` decoding is greedy, so the seed does not
affect the output.

The split flags mirror the Phase 2.1 harness (`--rpc`, `--tensor-split 1,1,1`,
`--ctx-size`, `--verbose`), which is not modified. The parity test duplicates
the harness's small process setup, which is allowed; if the harness ever gains
flags that affect numerics, this test must be updated or the harness change
reported rather than silently diverged from.

A PASS also requires the split evidence from the verbose coordinator log:
at least one layer assigned to `RPC0` and one to `RPC1`, non-zero model and KV
buffers on both, and no `RPC handshake failed` / `version mismatch` / `Remote
RPC server crashed` marker. Observed layout: `RPC0` layers 0-3 (4 layers),
`RPC1` layers 4-6 (3 layers); buffers `RPC0` model 2.14 / KV 1.12 MiB and
`RPC1` model 10.41 / KV 0.56 MiB. If the split silently fell back to CPU, the
test exits 3 (invalid run), never PASS.

## Deterministic acceptance criterion

Definitions:

- A **trial** is one independent split run plus one independent single-node run,
  each with freshly started processes (no reused server or KV cache).
- **N** is `--trials` (default 3). The verdict requires all N trials to pass.

Criteria, all of which must hold for every trial:

1. **HTTP/API** — both sides return HTTP 200 with non-empty assistant content.
2. **Split topology** — layers on both `RPC0` and `RPC1`, non-zero model/KV
   buffers on both, clean handshake (same evidence as the Phase 2.1 harness).
3. **Same build/config** — the coordinator's build commit equals the
   `llama-server --version` commit (`7f6ead1` here); both RPC workers report the
   same RPC protocol version (`11.0.0` here); the same llama-server binary path
   and the same model path/bytes (sha256 recorded) are used by both legs.
4. **Model id** — the `/v1/models` id and the response `model` echo are identical
   on both sides.
5. **Content** — byte-identical by default. With `--normalize-whitespace`, the
   contents must be identical after collapsing every whitespace run to one space
   and stripping the ends; the JSON still records `content.exact=false`, so a
   whitespace-only pass is visible rather than hidden. Without the flag, a
   whitespace-only difference fails.
6. **Usage** — the usage objects are identical, including every field
   (`prompt_tokens`, `completion_tokens`, `total_tokens`, and any extra fields
   such as `prompt_tokens_details.cached_tokens`).

**Verdict:** PASS iff criteria 1-6 hold for all N trials. Any content/model-id/
usage failure after a valid run is exit 4. Any startup failure, split-not-used,
same-build failure, or API-contract failure is exit 3 (the parity question was
not validly tested). Usage/argument errors are exit 2.

On a content mismatch the remaining trials still run, so the report shows the
full picture (for example 2/3) and every measured difference; the verdict is
still FAIL. There is no retry-on-success, no tolerance window, no fuzzy
matching, no automatic re-run that converts a mismatch into a pass, and no
timing-based threshold. Pass/fail is a pure function of the observed responses
and the recorded artifacts.

Exit codes:

| code | meaning |
| --- | --- |
| 0 | PASS: all N trials matched under the criterion |
| 2 | usage error, or a required binary/model is missing |
| 3 | infrastructure/invalid run: startup timeout, split not actually used, same-build assertion failed, or API contract not met |
| 4 | parity mismatch: at least one valid trial differed in model id, content, or usage |

## Run

Defaults resolve the paths used here. From the repo root:

```sh
python3 scripts/two_node_parity_test.py --trials 3
```

With explicit paths and the exact workload:

```sh
python3 scripts/two_node_parity_test.py \
  --model /home/ryan/Ghostlink/models/stories15M-q4_0.gguf \
  --llama-server /home/ryan/.local/llama/src/build/bin/llama-server \
  --rpc-server /home/ryan/.local/llama/src/build/bin/ggml-rpc-server \
  --prompt 'Reply with exactly: OK' \
  --max-tokens 16 --ctx-size 128 --tensor-split 1,1,1 \
  --trials 3
```

Other options: `--json-out PATH` writes a machine-readable record
(params, artifact sha256s, build info, per-trial split/single responses and
checks, verdict, exit code); `--keep-logs` retains coordinator/worker logs on
success; `--normalize-whitespace` enables criterion 5's normalized mode;
`--dry-run` prints the resolved paths and both command lines; `--timeout`
sets the startup timeout. Logs are removed on PASS and kept (and printed) on
FAIL.

Example output (one trial; all three were identical):

```text
trial 1/3
  split  : layers RPC0=4 RPC1=3 | buffers RPC0-kv=1.12MiB, RPC0-model=2.14MiB, RPC1-kv=0.56MiB, RPC1-model=10.41MiB | content='Suddenled, a big, scary monster appeared in front of' | usage={"completion_tokens": 16, "prompt_tokens": 34, "prompt_tokens_details": {"cached_tokens": 0}, "total_tokens": 50} | finish=length
  single : local (no RPC) | content='Suddenled, a big, scary monster appeared in front of' | usage={"completion_tokens": 16, "prompt_tokens": 34, "prompt_tokens_details": {"cached_tokens": 0}, "total_tokens": 50} | finish=length
  checks : model_id=OK | content=OK(exact) | usage=OK | split_rpc=OK | same_build=OK
...
RESULT: PASS — 3/3 trials matched (model id, content exact, usage, genuine two-worker RPC split, same build)
```

## Observed results

Command, run as separate processes (JSON-backed sets used `--json-out`;
output-only re-runs omitted it):

```sh
python3 scripts/two_node_parity_test.py --trials 3 --json-out /tmp/parity-run-$i.json
```

Results:

- All 9 invocations (3 JSON-backed, 3 output-only re-runs, 3 final
  JSON-backed) exited 0 with `3/3 trials matched`; 27/27 paired trials match.
- JSON-backed variance check over 9 trials: content equal 9/9, usage equal 9/9,
  model id and response echo equal 9/9; distinct contents 1, distinct usages
  1, distinct layer/buffer layouts 1.
- Content on both sides: `Suddenled, a big, scary monster appeared in front of`
  (52 characters), `finish_reason: length`.
- Usage on both sides:
  `{"completion_tokens": 16, "prompt_tokens": 34, "prompt_tokens_details": {"cached_tokens": 0}, "total_tokens": 50}`.
- Split layout: `RPC0` = layers 0-3, `RPC1` = layers 4-6; buffers as listed
  above.
- Same-build evidence: coordinator commit `7f6ead1` == `llama-server --version`
  commit; RPC protocol `11.0.0` on both workers; model sha256
  `66967fbece6dbe97886593fdbb73589584927e29119ec31f08090732d1861739`.
- The model id is the absolute GGUF path on both sides (this build's `/v1/models`
  behavior), and both responses echo it.
- No variance was observed across the 9 trials or the 3 invocations. The test
  collects no latency/throughput data; the few seconds a 3-trial invocation
  takes is test runtime, not a performance measurement.

## Negative/edge verification (performed)

The production script was not altered for these; differences were injected into
the responses/objects returned by the run functions in a scratch driver, then
the real `main()`/exit-code/JSON path was exercised:

- forced content difference (single side appends ` X`) -> exit 4, reason
  `content differs`, JSON records first difference offset 52, common prefix 52,
  both reprs, `whitespace_only: false`;
- whitespace-only difference (trailing spaces) without `--normalize-whitespace`
  -> exit 4 with the whitespace-specific reason; with the flag -> exit 0 with
  `content.exact=false`, `content.normalized=true` recorded;
- usage difference (`completion_tokens` 16 -> 17) -> exit 4, `usage differs`;
- model id difference -> exit 4, `model id differs`;
- split evidence removed (layers/buffers cleared) -> exit 3, `invalid parity
  run: split leg did not use both RPC workers ...` (not exit 4);
- bogus `--rpc-server` (`/bin/true`, exits immediately) -> exit 3 with the
  worker listen failure and logs kept.

Real CLI paths were also checked: missing model -> exit 2; `--temperature 0.5`
-> exit 2; `--tensor-split 1,1` -> exit 2; `--dry-run` prints both command
lines; `py_compile` passes.

## Failure interpretation

- **Exit 4 (parity mismatch):** a real measured difference on a valid run.
  Investigate before changing anything: confirm the header's build/model/workload
  and the split evidence, then read the JSON's first-difference offset, common
  prefix, both contents, and usage. Causes could include genuine split
  numerics/partitioning behavior, a config divergence (for example asymmetric
  thread counts or graph partitioning caused by topology), or an environmental
  change. Do not widen the criterion, add retries, or special-case the observed
  string to force a pass.
- **Exit 3 (invalid run):** the parity question was not validly tested (startup,
  RPC not actually used, same-build assertion failed, API contract not met).
  Fix the environment/config and rerun. Do not read exit 3 as parity success or
  failure.
- **Exit 2 (usage/setup):** nothing was compared.

## Relationship to the repo and process rules

- Owns only `scripts/two_node_parity_test.py` and this document. It does not
  modify `scripts/two_node_split_harness.py`, the Makefile, CI workflows, or
  `docs/PHASE2_TWO_NODE.md`, and it does not commit/push/change branches.
- Not wired into `make verify` or CI. `make two-node` still runs the Phase 2.1
  harness. Adding this gate to CI would be a separate change requiring the same
  RPC-enabled build and GGUF prerequisites.
- Determinism caveat: the test fixes model/prompt/`max_tokens`/temperature 0/
  seed/context/split and restarts both configurations per trial, but it does not
  pin thread counts; llama.cpp's auto thread count is whatever the build selects
  (4 on this N97 here). If a future environment yields asymmetric thread counts
  or different graph partitioning by topology, a real difference may appear and
  the test will report it rather than normalize it. Longer prompts, larger
  `max_tokens`, other models, and concurrent requests are out of scope and could
  expose differences this 16-token workload does not.

## License

Apache-2.0 with the core. llama.cpp is MIT; the GGUF has its own license. This
repo does not vendor the binaries or the model.
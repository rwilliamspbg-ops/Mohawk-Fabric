# Real FL Beta gate — 2027-01-02

**Status: PASS — 6/6 scenarios, 205 harness assertions, 0 failures, 0 notes/unverified.**

This is the real HF/PEFT → Go coordinator → merged adapter → GGUF → llama.cpp
gate, not the 2D harness and not the toy WAN/BFT matrix. The run uses the
`tests/fixtures/fl-tiny-llama` fixture; the fixture SHA256SUMS verify clean.

## Command

```text
python3 scripts/fl_beta_real_acceptance.py \
  --venv C:/Users/rwill/AppData/Local/Python/pythoncore-3.14-64/python.exe \
  --llama-src /c/Users/rwill/Ghostlink/third_party/llama.cpp \
  --workdir /tmp/fl_beta_real_20270102d \
  --keep-workdir
```

Environment: Python 3.14.8 with torch 2.14.1+cpu, transformers 5.27.1,
peft 0.22.0; llama.cpp `v0.6.0-148-gcbe28bb3c` (server
`0.5.0-dev (build 11382, commit 11fe02151)`); Go coordinator built from the
repo. The full log is [`fl_beta_real_run4.log`](fl_beta_real_run4.log).

## Results

| Scenario | Assertions | Result | Duration |
| --- | ---: | --- | ---: |
| real-1. 3-client FedAvg | 46 | PASS | 43.82s |
| real-2. 3-client median + outlier | 39 | PASS | 39.96s |
| real-3. 5-client MultiKrum f=1 + outlier | 43 | PASS | 60.53s |
| real-4. determinism (fresh server/clients) | 10 | PASS | 60.46s |
| real-5. restart/auth/metrics/tamper | 23 | PASS | 33.83s |
| real-6. negative cases (fail closed) | 44 | PASS | 97.17s |
| **Total** | **205** | **6/6 PASS** | **~5.2 min** |

The log contains 233 `[PASS]` lines: 205 harness assertions plus preflight,
probe, and engine-evidence lines. The summary is
`6 passed, 0 failed, 0 note(s), 0 unverified`.

Key artifacts:

- FedAvg digest: `sha256:a4680f25ecbb38b070bba970e3b2a6e73fc968c84ff5f3e113604cf891642ada`
- Median digest: `sha256:2ddfe1a0120a1f82f08b392a66c19656057b4624a9586299e8aa9236db03f821`
- MultiKrum digest: `sha256:520067fcee3ada489a2b2ac0701f4af2b08697c3871fa87c04bf121e6696bd83`; selected `[2, 3]`, excludes outlier index 4
- Determinism artifact: `sha256:13a4041de54315bed708c901c7b2614f10136090f95dac49db9cca1b3b865a47`; aggregate max diff `0`
- Production artifact: `sha256:55c2832ef87fbff4608b3953c0514b5c4b40285f6227a9e935961ff131cb2a5b`
- Negative/duplicate round: `sha256:40619122b97cac2b49b509e67006f6d212b39f42ef69881cdb03cc75e949f869`
- Recovery round: `sha256:716467d7e0c4f04dd11a4042483cfa6d7fb6be63897713cae0c1b9f10263d51c`

Engine checks: each merged adapter converted to a 1248-byte LoRA GGUF (scaled
diagnostics 1280 bytes), tensor check OK, and `llama-server --lora /completion`
returned HTTP 200 with 24 tokens. The scaled diagnostic adapter changed the
output; the exact-adapter content is informational because the tiny fixture
may not flip tokens.

## Fail-closed negatives covered

Bad digest → 409/400/422 and round `failed`; non-finite update → 400 and round
`planned`; dimension mismatch → 422 and round `failed`; duplicate client → 409
while the valid round still aggregates/publishes; publish before complete →
409; second publish → 409; adapter/dimension shape mismatches → 400 and no
round; unknown participant → 409 and is excluded; tamper/signature failures
are rejected and the restart preserves the published artifact.

## Harness/tooling changes in this run

- `scripts/fl_beta_real_acceptance.py`: `publish`/`complete` recover from a
  `ConnectionResetError` by re-reading the round and returning the same contract
  fields when the round is already aggregated/published; a scenario that runs
  zero checks now fails instead of passing; the real-5 detail string is accurate.
- `scripts/fl_real_env_check.py`: accepts MSYS `/c/...` paths on Windows and the
  llama.cpp root `convert_lora_to_gguf.py`; explicit check exits 0.

No scenario assertions were changed to make the gate pass.

## Limits

This is an end-to-end functional gate on a tiny 1-layer Llama fixture (64-dim
adapter, up to 5 clients), loopback/token auth. It is not a production-scale,
production-WAN, mTLS, plugin, or full-model training claim. The 2D fast gate
(14/14, 0 failed, 2 notes; `fast2d_14of14.log`) and the toy WAN/BFT matrix are
separate results. The 2D harness's complete/publish helpers were also hardened
against connection resets; the 14/14 rerun uses that build.
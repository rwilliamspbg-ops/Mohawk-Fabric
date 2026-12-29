#!/usr/bin/env python3
"""Phase 2.5: cross-LAN split-inference harness.

Coordinator on one host, two ggml-rpc workers on another (or on loopback for a
control run), with llama.cpp doing the tensor split directly. This harness talks
to llama.cpp's RPC protocol; it does NOT use the Mohawk Fabric Gateway, control
plane, or contract, and it makes no claim about them.

Topology (default LAN run):

    coordinator (B, 10.0.0.29)                workers (A/WSL, 10.0.0.87)
    llama-server --rpc 10.0.0.87:5600   --->  TCP relay on A  --->  WSL 127.0.0.1:5555
                    --rpc 10.0.0.87:5601   --->  TCP relay on A  --->  WSL 127.0.0.1:5556

The A-side relay is a plain TCP proxy; it exists because WSL's loopback is not
directly reachable from B. B only ever sees the relay endpoints.

What it verifies
----------------
* both RPC endpoints received model and KV buffers and at least one layer;
* /v1/chat/completions returned HTTP 200 with non-empty content;
* (with --compare-baseline) the split answer matches a full-model baseline on
  the coordinator host for the same prompt/temperature/max tokens;
* optional --loopback-control also runs the same split with local workers and
  reports latency/throughput, so the LAN number is not compared against itself.

Latency/throughput come from a streaming chat completion (TTFT and tokens/s).
The script never fakes PASS: missing remote layers/buffers, unreachable RPC
endpoints, or a content mismatch are failures.

Exit codes: 0 PASS, 2 setup/topology error, 3 correctness/evidence failure.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import socket
import statistics
import subprocess
import sys
import tempfile
import time
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from urllib import error, request

DEFAULT_PROMPT = "Reply with exactly: OK"
DEFAULT_MODEL_CANDIDATES = (
    "~/Ghostlink/models/stories15M-q4_0.gguf",
    "~/models/stories15M-q4_0.gguf",
)
LLAMA_CANDIDATES = (
    "~/.local/llama/src/build/bin/llama-server",
    "~/Ghostlink/bin/llama-server",
)
RPC_CANDIDATES = (
    "~/.local/llama/src/build/bin/ggml-rpc-server",
    "~/Ghostlink/bin/ggml-rpc-server",
)
BAD_MARKERS = (
    "RPC handshake failed",
    "version mismatch",
    "Remote RPC server crashed",
)


def eprint(*args: object) -> None:
    print(*args, file=sys.stderr)


def free_port() -> int:
    sock = socket.socket()
    try:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])
    finally:
        sock.close()


def wait_port(host: str, port: int, timeout: float) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with socket.create_connection((host, port), timeout=0.2):
                return True
        except OSError:
            time.sleep(0.05)
    return False


def http_json(url: str, payload: dict | None = None, timeout: float = 5.0):
    data = None if payload is None else json.dumps(payload).encode()
    req = request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json"} if data is not None else {},
        method="POST" if data is not None else "GET",
    )
    with request.urlopen(req, timeout=timeout) as resp:
        return resp.status, json.loads(resp.read())


def wait_ready(base: str, timeout: float) -> str:
    """Return the model id advertised by /v1/models once the server is loaded."""
    deadline = time.monotonic() + timeout
    last_err: Exception | None = None
    while time.monotonic() < deadline:
        try:
            status, body = http_json(f"{base}/v1/models", timeout=1.0)
            if status == 200:
                models = body.get("data") or []
                if models:
                    return str(models[0].get("id") or "")
        except Exception as exc:  # noqa: BLE001 - retry until timeout
            last_err = exc
        time.sleep(0.2)
    raise RuntimeError(f"coordinator did not expose /v1/models: {last_err}")


def chat(
    base: str,
    payload: dict,
    *,
    stream: bool,
    timeout: float,
) -> dict:
    """Run one chat completion, optionally streaming, and time it."""
    url = f"{base}/v1/chat/completions"
    body = dict(payload)
    if stream:
        body["stream"] = True
        body["stream_options"] = {"include_usage": True}
    data = json.dumps(body).encode()
    req = request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    started = time.monotonic()
    content_parts: list[str] = []
    usage: dict | None = None
    finish_reason: str | None = None
    ttft: float | None = None
    status = 0
    if stream:
        try:
            with request.urlopen(req, timeout=timeout) as resp:
                status = resp.status
                for raw in resp:
                    line = raw.decode("utf-8", "replace").strip()
                    if not line.startswith("data:"):
                        continue
                    piece = line[5:].strip()
                    if piece == "[DONE]":
                        break
                    try:
                        obj = json.loads(piece)
                    except json.JSONDecodeError:
                        continue
                    choice = (obj.get("choices") or [{}])[0]
                    delta = choice.get("delta") or {}
                    if delta.get("content"):
                        if ttft is None:
                            ttft = time.monotonic() - started
                        content_parts.append(delta["content"])
                    if obj.get("usage"):
                        usage = obj["usage"]
                    if choice.get("finish_reason"):
                        finish_reason = choice["finish_reason"]
        except error.HTTPError as exc:
            status = exc.code
            raise RuntimeError(f"HTTP {status}: {exc.read()[:500]!r}") from exc
    else:
        try:
            status, body_out = http_json(url, body, timeout=timeout)
        except error.HTTPError as exc:
            raise RuntimeError(f"HTTP {exc.code}: {exc.read()[:500]!r}") from exc
        choice = (body_out.get("choices") or [{}])[0]
        content_parts = [str((choice.get("message") or {}).get("content") or "")]
        usage = body_out.get("usage")
        finish_reason = choice.get("finish_reason")
    elapsed = time.monotonic() - started
    content = "".join(content_parts)
    if usage is None:
        usage = {}
    completion_tokens = usage.get("completion_tokens")
    prompt_tokens = usage.get("prompt_tokens")
    tok_per_s = None
    if completion_tokens and elapsed > 0:
        tok_per_s = completion_tokens / elapsed
    return {
        "status": status,
        "content": content,
        "usage": usage,
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "ttft_ms": None if ttft is None else round(ttft * 1000, 1),
        "latency_ms": round(elapsed * 1000, 1),
        "completion_tok_s": None if tok_per_s is None else round(tok_per_s, 2),
        "finish_reason": finish_reason,
    }


def resolve_binary(explicit: str | None, candidates: tuple[str, ...]) -> Path | None:
    if explicit:
        path = Path(explicit).expanduser()
        return path if path.is_file() else None
    for candidate in candidates:
        path = Path(os.path.expanduser(candidate))
        if path.is_file():
            return path
    found = shutil.which(Path(candidates[0]).name)
    return Path(found) if found else None


def resolve_model(explicit: str | None) -> Path | None:
    if explicit:
        path = Path(explicit).expanduser()
        return path if path.is_file() else None
    for candidate in DEFAULT_MODEL_CANDIDATES:
        path = Path(os.path.expanduser(candidate))
        if path.is_file():
            return path
    return None


def parse_log(
    log_text: str,
) -> tuple[dict[str, set[int]], dict[tuple[str, str], float], dict[str, dict[str, float]]]:
    layers: dict[str, set[int]] = defaultdict(set)
    buffers: dict[tuple[str, str], float] = defaultdict(lambda: 0.0)
    endpoint_buffers: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))

    for match in re.finditer(
        r"load_tensors:\s*layer\s+(\d+)\s+assigned to device\s+(RPC\d+)",
        log_text,
    ):
        layers[match.group(2)].add(int(match.group(1)))

    # The log names devices RPC0/RPC1; the port is in the bracket. In some
    # builds the bracket label is repeated (RPC0) for both endpoints while the
    # layer lines use RPC0/RPC1, so key buffers by endpoint, not by the label.
    buffer_re = re.compile(
        r"(RPC\d+)\[([^\]]+)\]\s+(model|KV)\s+buffer size\s*=\s*"
        r"([0-9.]+)\s*MiB",
        re.IGNORECASE,
    )
    for match in buffer_re.finditer(log_text):
        _label, endpoint, kind, size = match.groups()
        endpoint_buffers[endpoint][kind.lower()] = max(
            endpoint_buffers[endpoint][kind.lower()], float(size)
        )
        buffers[(endpoint, kind.lower())] = max(
            buffers[(endpoint, kind.lower())], float(size)
        )

    return dict(layers), dict(buffers), dict(endpoint_buffers)


def measure_chat(base: str, payload: dict, *, trials: int, timeout: float) -> dict:
    """Warm up, then run N measured streaming completions and take medians."""

    def one() -> dict:
        result = chat(base, payload, stream=True, timeout=timeout)
        if result["status"] != 200:
            raise RuntimeError(f"chat completion returned HTTP {result['status']}")
        if not result["content"].strip():
            raise RuntimeError("chat completion returned empty content")
        return result

    one()  # warm-up: model/tensor handshake is not part of the steady-state number
    samples = [one() for _ in range(max(1, trials))]
    latencies = [s["latency_ms"] for s in samples]
    ttfts = [s["ttft_ms"] for s in samples if s["ttft_ms"] is not None]
    tok_s = [s["completion_tok_s"] for s in samples if s["completion_tok_s"] is not None]
    contents = [s["content"] for s in samples]
    return {
        "content": samples[0]["content"],
        "usage": samples[0]["usage"],
        "ttft_ms": round(statistics.median(ttfts), 1) if ttfts else None,
        "latency_ms": round(statistics.median(latencies), 1),
        "completion_tok_s": round(statistics.median(tok_s), 2) if tok_s else None,
        "finish_reason": samples[0]["finish_reason"],
        "trial_latencies_ms": latencies,
        "trial_ttfts_ms": ttfts,
        "trial_tok_s": tok_s,
        "content_consistent": len({c.strip() for c in contents}) == 1,
        "trials": len(samples),
    }


def stop_process(proc: subprocess.Popen | None, timeout: float = 3.0) -> None:
    if proc is None or proc.poll() is not None:
        return
    proc.terminate()
    try:
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=timeout)


def start_process(
    cmd: list[str], log_path: Path
) -> tuple[subprocess.Popen, object]:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_file = open(log_path, "wb")
    proc = subprocess.Popen(
        cmd,
        stdout=log_file,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    return proc, log_file


def coordinator_command(
    llama: Path,
    model: Path,
    *,
    host: str,
    port: int,
    ctx_size: int,
    rpc_endpoints: list[str] | None,
    tensor_split: str,
) -> list[str]:
    cmd = [str(llama), "-m", str(model)]
    if rpc_endpoints:
        cmd += ["--rpc", ",".join(rpc_endpoints), "--tensor-split", tensor_split]
    cmd += [
        "--host",
        host,
        "--port",
        str(port),
        "--ctx-size",
        str(ctx_size),
        "--verbose",
        "--seed",
        "0",
    ]
    return cmd


def run_split(
    *,
    label: str,
    llama: Path,
    model: Path,
    rpc_server: Path | None,
    coord_host: str,
    coord_port: int,
    rpc_host: str,
    rpc_ports: list[int],
    remote: bool,
    tensor_split: str,
    ctx_size: int,
    max_tokens: int,
    prompt: str,
    timeout: float,
    worker_threads: int,
    trials: int,
    log_dir: Path,
) -> dict:
    run_log = log_dir / f"{label}.log"
    result: dict = {
        "label": label,
        "mode": "remote" if remote else "local",
        "coordinator": f"http://{coord_host}:{coord_port}",
        "rpc_endpoints": [f"{rpc_host}:{p}" for p in rpc_ports],
        "tensor_split": tensor_split,
        "log": str(run_log),
        "status": "FAIL",
        "error": None,
        "layers": {},
        "buffers_mib": {},
        "device_ports": {},
    }
    procs: list[tuple[subprocess.Popen, object]] = []
    try:
        if remote:
            for port in rpc_ports:
                if not wait_port(rpc_host, port, timeout=3.0):
                    raise RuntimeError(
                        f"RPC endpoint {rpc_host}:{port} is not accepting connections "
                        "(relay down, worker down, or wrong host/port)"
                    )
        else:
            if rpc_server is None:
                raise RuntimeError("local mode requires --rpc-server")
            for port in rpc_ports:
                cmd = [str(rpc_server), "-H", "127.0.0.1", "-p", str(port)]
                if worker_threads > 0:
                    cmd[1:1] = ["-t", str(worker_threads)]
                log_path = log_dir / f"{label}-rpc-{port}.log"
                proc, log_file = start_process(cmd, log_path)
                procs.append((proc, log_file))
            for port in rpc_ports:
                if not wait_port("127.0.0.1", port, timeout=5.0):
                    raise RuntimeError(f"local RPC worker did not listen on 127.0.0.1:{port}")

        coord_log = log_dir / f"{label}-coordinator.log"
        coord_proc, coord_file = start_process(
            coordinator_command(
                llama,
                model,
                host=coord_host,
                port=coord_port,
                ctx_size=ctx_size,
                rpc_endpoints=[f"{rpc_host}:{p}" for p in rpc_ports],
                tensor_split=tensor_split,
            ),
            coord_log,
        )
        procs.append((coord_proc, coord_file))

        try:
            model_id = wait_ready(f"http://{coord_host}:{coord_port}", timeout=timeout)
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError(f"coordinator did not become ready: {exc}") from exc

        payload = {
            "model": model_id,
            "messages": [{"role": "user", "content": prompt}],
            "max_tokens": max_tokens,
            "temperature": 0,
            "seed": 0,
        }
        completion = measure_chat(
            f"http://{coord_host}:{coord_port}",
            payload,
            trials=trials,
            timeout=max(30.0, timeout),
        )
        if not completion["content_consistent"]:
            raise RuntimeError("chat content changed between trials")

        # Let the coordinator flush the verbose load/device lines.
        time.sleep(0.5)
        log_text = coord_log.read_text(errors="replace")
        if any(marker in log_text for marker in BAD_MARKERS):
            raise RuntimeError("coordinator log contains an RPC handshake/version error")

        layers, buffers, endpoint_buffers = parse_log(log_text)
        result["layers"] = {dev: sorted(nums) for dev, nums in sorted(layers.items())}
        result["buffers_mib"] = {
            f"{endpoint}-{kind}": round(size, 2)
            for (endpoint, kind), size in sorted(buffers.items())
        }
        result["endpoint_buffers_mib"] = {
            endpoint: {kind: round(size, 2) for kind, size in sorted(kinds.items())}
            for endpoint, kinds in sorted(endpoint_buffers.items())
        }
        result["content"] = completion["content"]
        result["usage"] = completion["usage"]
        result["ttft_ms"] = completion["ttft_ms"]
        result["latency_ms"] = completion["latency_ms"]
        result["completion_tok_s"] = completion["completion_tok_s"]
        result["finish_reason"] = completion["finish_reason"]
        result["trials"] = completion["trials"]
        result["trial_latencies_ms"] = completion["trial_latencies_ms"]
        result["trial_ttfts_ms"] = completion["trial_ttfts_ms"]
        result["trial_tok_s"] = completion["trial_tok_s"]

        problems: list[str] = []
        for port in rpc_ports:
            endpoint = f"{rpc_host}:{port}"
            if endpoint not in endpoint_buffers:
                problems.append(f"no buffer lines for RPC endpoint {endpoint}")
                continue
            for kind in ("model", "kv"):
                if endpoint_buffers[endpoint].get(kind, 0.0) <= 0.0:
                    problems.append(f"endpoint {endpoint} has no {kind} buffer")
        layer_devices = {dev for dev, nums in layers.items() if nums}
        if len(layer_devices) < 2:
            problems.append(
                f"expected 2 RPC devices with layer assignments, got {sorted(layer_devices)}"
            )
        if not layers:
            problems.append("coordinator log has no layer assignments")
        if problems:
            raise RuntimeError("; ".join(problems))

        result["status"] = "PASS"
        return result
    except Exception as exc:  # noqa: BLE001 - CLI boundary
        result["error"] = str(exc)
        eprint(f"[{label}] FAIL: {exc}")
        if run_log.exists():
            tail = "\n".join(run_log.read_text(errors="replace").splitlines()[-40:])
            eprint("--- coordinator log (tail) ---\n" + tail)
        return result
    finally:
        for proc, _ in reversed(procs):
            stop_process(proc)
        for _, log_file in procs:
            try:
                log_file.close()
            except Exception:  # noqa: BLE001
                pass


def run_baseline(
    *,
    label: str,
    llama: Path,
    model: Path,
    coord_host: str,
    coord_port: int,
    ctx_size: int,
    max_tokens: int,
    prompt: str,
    timeout: float,
    trials: int,
    log_dir: Path,
) -> dict:
    run_log = log_dir / f"{label}.log"
    result: dict = {
        "label": label,
        "mode": "full",
        "coordinator": f"http://{coord_host}:{coord_port}",
        "rpc_endpoints": [],
        "tensor_split": None,
        "log": str(run_log),
        "status": "FAIL",
        "error": None,
        "layers": {},
        "buffers_mib": {},
        "device_ports": {},
    }
    proc = None
    log_file = None
    try:
        proc, log_file = start_process(
            coordinator_command(
                llama,
                model,
                host=coord_host,
                port=coord_port,
                ctx_size=ctx_size,
                rpc_endpoints=None,
                tensor_split="1,1,1",
            ),
            run_log,
        )
        model_id = wait_ready(f"http://{coord_host}:{coord_port}", timeout=timeout)
        payload = {
            "model": model_id,
            "messages": [{"role": "user", "content": prompt}],
            "max_tokens": max_tokens,
            "temperature": 0,
            "seed": 0,
        }
        completion = measure_chat(
            f"http://{coord_host}:{coord_port}",
            payload,
            trials=trials,
            timeout=max(30.0, timeout),
        )
        if not completion["content_consistent"]:
            raise RuntimeError("chat content changed between trials")
        result.update(
            {
                "status": "PASS",
                "content": completion["content"],
                "usage": completion["usage"],
                "ttft_ms": completion["ttft_ms"],
                "latency_ms": completion["latency_ms"],
                "completion_tok_s": completion["completion_tok_s"],
                "finish_reason": completion["finish_reason"],
                "trials": completion["trials"],
                "trial_latencies_ms": completion["trial_latencies_ms"],
                "trial_ttfts_ms": completion["trial_ttfts_ms"],
                "trial_tok_s": completion["trial_tok_s"],
            }
        )
        return result
    except Exception as exc:  # noqa: BLE001
        result["error"] = str(exc)
        eprint(f"[{label}] FAIL: {exc}")
        if run_log.exists():
            tail = "\n".join(run_log.read_text(errors="replace").splitlines()[-40:])
            eprint("--- baseline log (tail) ---\n" + tail)
        return result
    finally:
        stop_process(proc)
        if log_file is not None:
            try:
                log_file.close()
            except Exception:  # noqa: BLE001
                pass


def is_loopback(host: str) -> bool:
    return host in {"127.0.0.1", "::1", "localhost", "0.0.0.0"}


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__.split("\n\n")[0],
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--model", help="path to a small GGUF")
    parser.add_argument("--llama-server", help="path to llama-server (same build as RPC)")
    parser.add_argument("--rpc-server", help="path to ggml-rpc-server (local workers only)")
    parser.add_argument("--tensor-split", default="4,3,0", help="coordinator,worker0,worker1 layer shares")
    parser.add_argument("--ctx-size", type=int, default=128)
    parser.add_argument("--prompt", default=DEFAULT_PROMPT)
    parser.add_argument("--max-tokens", type=int, default=16)
    parser.add_argument("--trials", type=int, default=3, help="measured completions after one warm-up")
    parser.add_argument("--coordinator-host", default="127.0.0.1", help="bind/query address for llama-server")
    parser.add_argument("--coordinator-port", type=int, default=0, help="0 = free port")
    parser.add_argument("--rpc-host", default="127.0.0.1", help="RPC worker host (relay endpoint for LAN)")
    parser.add_argument("--rpc-ports", default="", help="comma-separated RPC ports (required for remote workers)")
    parser.add_argument("--workers", type=int, default=2)
    parser.add_argument("--timeout", type=float, default=120.0, help="startup/request timeout")
    parser.add_argument("--keep-logs", action="store_true", help="keep logs on success too")
    parser.add_argument("--log-dir", help="write logs here instead of a temp dir (keeps them)")
    parser.add_argument("--json-out", help="write the results JSON here")
    parser.add_argument("--compare-baseline", action="store_true", help="run a full-model baseline on the coordinator host")
    parser.add_argument("--loopback-control", action="store_true", help="also run a local-worker loopback split")
    parser.add_argument("--worker-threads", type=int, default=0, help="threads for spawned local RPC workers (0 = binary default)")
    parser.add_argument("--require-non-loopback", action="store_true", help="fail if coordinator/rpc hosts are loopback")
    parser.add_argument("--dry-run", action="store_true", help="print resolved paths/commands and exit")
    args = parser.parse_args()

    if args.workers != 2:
        eprint("this harness is the 2-worker case; use --workers 2")
        return 2
    split_values = [part for part in args.tensor_split.split(",") if part]
    if len(split_values) != 3:
        eprint("--tensor-split needs 3 values for coordinator,worker0,worker1")
        return 2
    if args.coordinator_port and not (1 <= args.coordinator_port <= 65535):
        eprint("--coordinator-port out of range")
        return 2

    model = resolve_model(args.model)
    llama = resolve_binary(args.llama_server, LLAMA_CANDIDATES)
    rpc = resolve_binary(args.rpc_server, RPC_CANDIDATES)
    rpc_server = rpc
    if model is None or llama is None:
        eprint("missing required model or llama-server")
        if model is None:
            eprint(f"  model: pass --model or place a GGUF at one of: {DEFAULT_MODEL_CANDIDATES}")
        if llama is None:
            eprint(f"  llama-server: pass --llama-server or add one of: {LLAMA_CANDIDATES}")
        return 2

    remote = bool(args.rpc_ports.strip())
    if remote:
        rpc_ports = [int(part) for part in args.rpc_ports.split(",") if part.strip()]
        if len(rpc_ports) != args.workers:
            eprint(f"--rpc-ports needs exactly {args.workers} ports for {args.workers} workers")
            return 2
        # rpc_server stays resolved for --loopback-control; remote mode never spawns it.
    else:
        rpc_ports = [free_port() for _ in range(args.workers)]
        rpc_server = rpc or resolve_binary(None, RPC_CANDIDATES)
        if rpc_server is None:
            eprint("local mode requires --rpc-server or a ggml-rpc-server on PATH")
            return 2

    if args.require_non_loopback and (
        is_loopback(args.coordinator_host) or is_loopback(args.rpc_host)
    ):
        eprint("--require-non-loopback: coordinator/rpc host must not be loopback")
        return 2
    coord_port = args.coordinator_port or free_port()
    baseline_port = free_port()
    log_dir = Path(args.log_dir).expanduser() if args.log_dir else Path(
        tempfile.mkdtemp(prefix="mf-lan-")
    )
    log_dir.mkdir(parents=True, exist_ok=True)

    if args.dry_run:
        print("model:", model)
        print("llama-server:", llama)
        print("rpc-server:", rpc_server)
        print("coordinator:", f"{args.coordinator_host}:{coord_port}")
        print("rpc endpoints:", [f"{args.rpc_host}:{p}" for p in rpc_ports], "(remote)" if remote else "(local)")
        print("tensor-split:", args.tensor_split)
        print("log dir:", log_dir)
        return 0

    commit = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=Path(__file__).resolve().parent.parent,
        capture_output=True,
        text=True,
    ).stdout.strip()

    results: dict = {
        "schema": "mf-lan-split-v1",
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "host": __import__("platform").node(),
        "repo_commit": commit,
        "model": str(model),
        "topology": {
            "coordinator_host": args.coordinator_host,
            "coordinator_port": coord_port,
            "rpc_host": args.rpc_host,
            "rpc_ports": rpc_ports,
            "worker_mode": "remote" if remote else "local",
            "non_loopback": not (
                is_loopback(args.coordinator_host) or is_loopback(args.rpc_host)
            ),
        },
        "split": {
            "tensor_split": args.tensor_split,
            "ctx_size": args.ctx_size,
            "max_tokens": args.max_tokens,
            "prompt": args.prompt,
        },
        "runs": {},
        "comparison": {},
        "blockers": [],
        "pass": False,
    }

    # Order: baseline first, then loopback control (if requested), then LAN.
    if args.compare_baseline:
        results["runs"]["full_baseline"] = run_baseline(
            label="full_baseline",
            llama=llama,
            model=model,
            coord_host=args.coordinator_host,
            coord_port=baseline_port,
            ctx_size=args.ctx_size,
            max_tokens=args.max_tokens,
            prompt=args.prompt,
            timeout=args.timeout,
            trials=args.trials,
            log_dir=log_dir,
        )

    if args.loopback_control:
        results["runs"]["loopback_split"] = run_split(
            label="loopback_split",
            llama=llama,
            model=model,
            rpc_server=rpc_server,
            coord_host="127.0.0.1",
            coord_port=free_port(),
            rpc_host="127.0.0.1",
            rpc_ports=[free_port() for _ in range(args.workers)],
            remote=False,
            tensor_split=args.tensor_split,
            ctx_size=args.ctx_size,
            max_tokens=args.max_tokens,
            prompt=args.prompt,
            timeout=args.timeout,
            worker_threads=args.worker_threads,
            trials=args.trials,
            log_dir=log_dir,
        )

    results["runs"]["lan_split"] = run_split(
        label="lan_split",
        llama=llama,
        model=model,
        rpc_server=rpc_server,
        coord_host=args.coordinator_host,
        coord_port=coord_port,
        rpc_host=args.rpc_host,
        rpc_ports=rpc_ports,
        remote=remote,
        tensor_split=args.tensor_split,
        ctx_size=args.ctx_size,
        max_tokens=args.max_tokens,
        prompt=args.prompt,
        timeout=args.timeout,
        worker_threads=args.worker_threads,
        trials=args.trials,
        log_dir=log_dir,
    )

    lan = results["runs"].get("lan_split", {})
    baseline = results["runs"].get("full_baseline", {})
    loop = results["runs"].get("loopback_split", {})

    if lan.get("status") != "PASS":
        results["blockers"].append(f"LAN split failed: {lan.get('error')}")
    if args.compare_baseline and baseline.get("status") != "PASS":
        results["blockers"].append(f"full-model baseline failed: {baseline.get('error')}")
    if args.loopback_control and loop.get("status") != "PASS":
        results["blockers"].append(f"loopback control failed: {loop.get('error')}")

    if lan.get("status") == "PASS" and baseline.get("status") == "PASS":
        same = lan["content"].strip() == baseline["content"].strip()
        results["comparison"]["content_matches_baseline"] = same
        results["comparison"]["baseline_content"] = baseline.get("content")
        results["comparison"]["lan_content"] = lan.get("content")
        if not same:
            results["blockers"].append(
                "split content differs from full-model baseline "
                f"(split={lan.get('content')!r} baseline={baseline.get('content')!r})"
            )
        if baseline.get("latency_ms") and lan.get("latency_ms"):
            results["comparison"]["latency_ms_lan_vs_baseline"] = round(
                lan["latency_ms"] - baseline["latency_ms"], 1
            )
            results["comparison"]["latency_ratio_lan_vs_baseline"] = round(
                lan["latency_ms"] / baseline["latency_ms"], 3
            )
    if loop.get("status") == "PASS" and lan.get("status") == "PASS":
        results["comparison"]["loopback_latency_ms"] = loop.get("latency_ms")
        results["comparison"]["lan_latency_ms"] = lan.get("latency_ms")
        results["comparison"]["lan_over_loopback_ms"] = round(
            lan["latency_ms"] - loop["latency_ms"], 1
        )
        results["comparison"]["lan_vs_loopback_ratio"] = round(
            lan["latency_ms"] / loop["latency_ms"], 3
        )

    results["pass"] = (
        lan.get("status") == "PASS"
        and (not args.compare_baseline or baseline.get("status") == "PASS")
        and results["comparison"].get("content_matches_baseline", True)
        and not results["blockers"]
    )

    if args.json_out:
        out = Path(args.json_out).expanduser()
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(results, indent=2) + "\n")

    print("PASS cross-LAN split inference" if results["pass"] else "FAIL cross-LAN split inference")
    print(f"  topology: coordinator={args.coordinator_host}:{coord_port} rpc={args.rpc_host}:{','.join(map(str, rpc_ports))} ({'remote' if remote else 'local'})")
    if lan.get("status") == "PASS":
        print(f"  layers: " + ", ".join(f"{dev}={len(nums)}" for dev, nums in sorted(lan["layers"].items())))
        print("  buffers MiB: " + ", ".join(f"{k}={v}" for k, v in sorted(lan["buffers_mib"].items())))
        print(f"  latency: {lan['latency_ms']} ms, TTFT {lan['ttft_ms']} ms, {lan['completion_tok_s']} tok/s")
        print(f"  content: {lan.get('content', '')[:200]!r}")
        print(f"  usage: {lan.get('usage', {})}")
    if baseline.get("status") == "PASS":
        print(f"  baseline full-model latency: {baseline['latency_ms']} ms, {baseline['completion_tok_s']} tok/s")
    if loop.get("status") == "PASS":
        print(f"  loopback split latency: {loop['latency_ms']} ms, {loop['completion_tok_s']} tok/s")
    for blocker in results["blockers"]:
        print(f"  blocker: {blocker}")
    print(f"  logs: {log_dir}")
    if args.json_out:
        print(f"  json: {Path(args.json_out).expanduser()}")
    return 0 if results["pass"] else 3


if __name__ == "__main__":
    sys.exit(main())
#!/usr/bin/env python3
"""Phase 2.1: two-node split-inference harness.

Runs two ggml-rpc workers and one llama.cpp coordinator on loopback, splits a
small GGUF across all three devices, and proves from the coordinator log that
both RPC workers received layers and buffers. The coordinator is queried over
OpenAI-compatible /v1/chat/completions.

This is a local loopback harness, not a LAN/GPU/failover test. It deliberately
does not link or vendor the AGPL plugin.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from collections import defaultdict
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


def wait_port(port: int, timeout: float) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.2):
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


def resolve_binary(explicit: str | None, candidates: tuple[str, ...]) -> Path | None:
    if explicit:
        path = Path(explicit).expanduser()
        return path if path.is_file() else None
    for candidate in candidates:
        path = Path(os.path.expanduser(candidate))
        if path.is_file():
            return path
    return Path(shutil.which(Path(candidates[0]).name)) if shutil.which(
        Path(candidates[0]).name
    ) else None


def resolve_model(explicit: str | None) -> Path | None:
    if explicit:
        path = Path(explicit).expanduser()
        return path if path.is_file() else None
    for candidate in DEFAULT_MODEL_CANDIDATES:
        path = Path(os.path.expanduser(candidate))
        if path.is_file():
            return path
    return None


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


def parse_split(log: str, rpc_ports: list[int]) -> tuple[set[str], dict[tuple[str, str], float]]:
    layers: dict[str, set[int]] = defaultdict(set)
    for match in re.finditer(
        r"load_tensors:\s*layer\s+(\d+)\s+assigned to device\s+(RPC\d+)",
        log,
    ):
        layers[match.group(2)].add(int(match.group(1)))

    port_to_dev = {str(port): f"RPC{i}" for i, port in enumerate(rpc_ports)}
    buffers: dict[tuple[str, str], float] = defaultdict(lambda: 0.0)
    pattern = re.compile(
        r"RPC\d+\[([^\]]+)\]\s+(model|KV)\s+buffer size\s*=\s*"
        r"([0-9.]+)\s*MiB",
        re.IGNORECASE,
    )
    for match in pattern.finditer(log):
        address = match.group(1)
        port = address.rsplit(":", 1)[-1]
        dev = port_to_dev.get(port, match.group(0).split("[")[0])
        key = (dev, match.group(2).lower())
        buffers[key] = max(buffers[key], float(match.group(3)))

    return layers, buffers


def stop_process(proc: subprocess.Popen, timeout: float = 3.0) -> None:
    if proc.poll() is not None:
        return
    proc.terminate()
    try:
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=timeout)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", help="path to a small GGUF (default: example stories15M)")
    parser.add_argument("--llama-server", help="path to llama-server (same build as RPC server)")
    parser.add_argument("--rpc-server", help="path to ggml-rpc-server (same build as llama-server)")
    parser.add_argument("--workers", type=int, default=2, help="RPC workers (must be 2)")
    parser.add_argument(
        "--tensor-split",
        help="comma-separated split for local + workers; default 1,1,1",
    )
    parser.add_argument("--ctx-size", type=int, default=128)
    parser.add_argument("--prompt", default=DEFAULT_PROMPT)
    parser.add_argument("--max-tokens", type=int, default=16)
    parser.add_argument("--timeout", type=float, default=120.0, help="startup timeout")
    parser.add_argument("--keep-logs", action="store_true", help="keep logs on success/failure")
    parser.add_argument("--dry-run", action="store_true", help="print commands and exit")
    args = parser.parse_args()

    if args.workers != 2:
        eprint("this harness is the Phase 2.1 two-node case; use --workers 2")
        return 2

    model = resolve_model(args.model)
    llama = resolve_binary(args.llama_server, LLAMA_CANDIDATES)
    rpc = resolve_binary(args.rpc_server, RPC_CANDIDATES)
    if model is None or llama is None or rpc is None:
        eprint("missing required tool/model")
        if model is None:
            eprint(f"  model: pass --model or place a GGUF at one of: {DEFAULT_MODEL_CANDIDATES}")
        if llama is None:
            eprint(f"  llama-server: pass --llama-server or add one of: {LLAMA_CANDIDATES}")
        if rpc is None:
            eprint(f"  ggml-rpc-server: pass --rpc-server or add one of: {RPC_CANDIDATES}")
        eprint("llama-server and ggml-rpc-server must come from the same llama.cpp build")
        return 2

    split = args.tensor_split or "1,1,1"
    split_values = [part for part in split.split(",") if part]
    if len(split_values) != args.workers + 1:
        eprint(f"--tensor-split needs {args.workers + 1} values for local + {args.workers} workers")
        return 2

    if args.dry_run:
        rpc_ports = [free_port() for _ in range(args.workers)]
        coord_port = free_port()
        print("model:", model)
        print("llama-server:", llama)
        print("ggml-rpc-server:", rpc)
        print("rpc ports:", rpc_ports)
        print("coordinator:", f"http://127.0.0.1:{coord_port}")
        print("command:", [
            str(llama), "-m", str(model),
            "--rpc", ",".join(f"127.0.0.1:{p}" for p in rpc_ports),
            "--tensor-split", split,
            "--host", "127.0.0.1", "--port", str(coord_port),
            "--ctx-size", str(args.ctx_size),
            "--verbose",
        ])
        return 0

    work = Path(tempfile.mkdtemp(prefix="mf-two-node-"))
    procs: list[tuple[subprocess.Popen, object]] = []
    logs: dict[str, Path] = {}
    ok = False
    failure = ""
    try:
        rpc_ports = [free_port() for _ in range(args.workers)]
        coord_port = free_port()
        base = f"http://127.0.0.1:{coord_port}"

        for index, port in enumerate(rpc_ports, 1):
            log_path = work / f"rpc-{index}.log"
            logs[f"rpc-{index}"] = log_path
            log_file = open(log_path, "wb")
            procs.append(
                (
                    subprocess.Popen(
                        [str(rpc), "-H", "127.0.0.1", "-p", str(port)],
                        stdout=log_file,
                        stderr=subprocess.STDOUT,
                    ),
                    log_file,
                )
            )

        for index, port in enumerate(rpc_ports, 1):
            if not wait_port(port, timeout=5.0):
                failure = f"RPC worker {index} did not listen on port {port}"
                raise RuntimeError(failure)

        coord_log = work / "coord.log"
        logs["coord"] = coord_log
        coord_file = open(coord_log, "wb")
        procs.append(
            (
                subprocess.Popen(
                    [
                        str(llama),
                        "-m",
                        str(model),
                        "--rpc",
                        ",".join(f"127.0.0.1:{port}" for port in rpc_ports),
                        "--tensor-split",
                        split,
                        "--host",
                        "127.0.0.1",
                        "--port",
                        str(coord_port),
                        "--ctx-size",
                        str(args.ctx_size),
                        "--verbose",
                    ],
                    stdout=coord_file,
                    stderr=subprocess.STDOUT,
                ),
                coord_file,
            )
        )

        try:
            model_id = wait_ready(base, timeout=args.timeout)
        except Exception as exc:  # noqa: BLE001 - report logs and exit
            failure = str(exc)
            raise RuntimeError(failure) from exc

        payload = {
            "model": model_id,
            "messages": [{"role": "user", "content": args.prompt}],
            "max_tokens": args.max_tokens,
            "temperature": 0,
        }
        status, body = http_json(
            f"{base}/v1/chat/completions",
            payload,
            timeout=min(60.0, max(10.0, args.timeout / 3)),
        )
        if status != 200:
            failure = f"chat completion returned HTTP {status}"
            raise RuntimeError(failure)
        content = (body.get("choices") or [{}])[0].get("message", {}).get("content", "")
        if not content.strip():
            failure = "chat completion returned empty content"
            raise RuntimeError(failure)

        # Let the coordinator flush the verbose load/device lines before parsing.
        time.sleep(0.2)
        coord_log_text = coord_log.read_text(errors="replace")
        bad_markers = (
            "RPC handshake failed",
            "version mismatch",
            "Remote RPC server crashed",
        )
        if any(marker in coord_log_text for marker in bad_markers):
            failure = "coordinator log contains an RPC handshake/version error"
            raise RuntimeError(failure)

        devices, buffers = parse_split(coord_log_text, rpc_ports)
        missing_devices = {f"RPC{i}" for i in range(args.workers)} - set(devices)
        if missing_devices:
            failure = f"no layer assignments for RPC workers: {sorted(missing_devices)}"
            raise RuntimeError(failure)
        missing_buffers = [
            (dev, kind)
            for dev in (f"RPC{i}" for i in range(args.workers))
            for kind in ("model", "kv")
            if buffers.get((dev, kind), 0.0) <= 0.0
        ]
        if missing_buffers:
            failure = f"missing/non-zero buffers for: {missing_buffers}"
            raise RuntimeError(failure)

        ok = True
        layers = {dev: len(devices[dev]) for dev in sorted(devices)}
        print("PASS two-node split inference")
        print(f"  model: {model}")
        print(f"  coordinator: {base}")
        print("  rpc workers: " + ", ".join(f"127.0.0.1:{p}" for p in rpc_ports))
        print(f"  layers: {layers}")
        print(
            "  buffers MiB: "
            + ", ".join(
                f"{dev}-{kind}={buffers.get((dev, kind), 0.0):.2f}"
                for dev in (f"RPC{i}" for i in range(args.workers))
                for kind in ("model", "kv")
            )
        )
        print(f"  content: {content.strip()[:200]}")
        print(f"  usage: {body.get('usage', {})}")
        return 0
    except Exception as exc:  # noqa: BLE001 - CLI boundary
        failure = str(exc)
        eprint(f"FAIL: {failure}")
        if "coord" in logs:
            eprint("--- coordinator log (tail) ---")
            print("\n".join(logs["coord"].read_text(errors="replace").splitlines()[-80:]), file=sys.stderr)
        for name in ("rpc-1", "rpc-2"):
            if name in logs:
                eprint(f"--- {name} log (tail) ---")
                print("\n".join(logs[name].read_text(errors="replace").splitlines()[-40:]), file=sys.stderr)
        return 3 if failure.startswith(("chat", "coordinator", "no layer", "missing", "this harness")) else 2
    finally:
        # Stop the coordinator first so its shutdown does not race the workers.
        for proc, _ in reversed(procs):
            stop_process(proc)
        for _, log_file in procs:
            try:
                log_file.close()
            except Exception:  # noqa: BLE001
                pass
        if ok and not args.keep_logs:
            shutil.rmtree(work, ignore_errors=True)
        else:
            eprint(f"logs: {work}")


if __name__ == "__main__":
    raise SystemExit(main())
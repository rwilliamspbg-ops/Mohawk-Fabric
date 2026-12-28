#!/usr/bin/env python3
"""Phase 2.3: two-node API-key authorization test.

Starts the same topology as the Phase 2.1 split harness (two ggml-rpc workers
plus one llama.cpp coordinator on loopback, tensor-split 1,1,1), but brings the
coordinator up with `--api-key-file` pointing at a key generated at run time.
Asserts the HTTP contract of that build:

  /v1/chat/completions, no Authorization header   -> 401
  /v1/chat/completions, wrong Bearer key          -> 401
  /v1/chat/completions, correct key               -> 200 + non-empty content
  /health                                         -> 200 with no key, with a
                                                  wrong key, and with the right
                                                  key

The /health row is the interesting one: llama.cpp 1.1.1-dev does not protect
its liveness endpoint, so /health answers 200 {"status":"ok"} to an anonymous
request and even to a wrong key. That is asserted as observed rather than
assumed, and docs/PHASE2_AUTHZ.md records it. If a build starts enforcing auth
on /health, this test fails on purpose and the document must be updated.

Determinism: ephemeral ports, ephemeral key (secrets.token_hex), no repo
state, all processes stopped and temp dir removed on exit. The key is written
to a 0600 file in a temp dir and is never printed; the requests use only
loopback addresses. Exit 0 = pass, 2 = missing tool/model/unsupported flag,
3 = assertion failure.

This is a local loopback harness, not a LAN/GPU/failover test.
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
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

# Expected statuses, taken from observation of llama-server 1.1.1-dev
# (commit 7f6ead1) rather than from assumption. They are the test's contract.
CHAT_NO_KEY_EXPECTED = 401
CHAT_WRONG_KEY_EXPECTED = 401
CHAT_VALID_KEY_EXPECTED = 200
HEALTH_EXPECTED = 200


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


def parse_body(raw: bytes) -> object | str:
    try:
        return json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        return raw.decode(errors="replace")


def http_json(
    url: str,
    payload: dict | None = None,
    api_key: str | None = None,
    timeout: float = 30.0,
) -> tuple[int, object | str]:
    """POST/GET JSON. api_key=None sends no Authorization header at all."""
    data = None if payload is None else json.dumps(payload).encode()
    headers = {"Content-Type": "application/json"} if data is not None else {}
    if api_key is not None:
        headers["Authorization"] = f"Bearer {api_key}"
    req = request.Request(
        url,
        data=data,
        headers=headers,
        method="POST" if data is not None else "GET",
    )
    try:
        with request.urlopen(req, timeout=timeout) as resp:
            return resp.status, parse_body(resp.read())
    except error.HTTPError as exc:
        return exc.code, parse_body(exc.read())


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


def wait_ready(base: str, key: str, timeout: float) -> str:
    """Wait for the coordinator and return the model id it advertises."""
    deadline = time.monotonic() + timeout
    last_err: Exception | None = None
    while time.monotonic() < deadline:
        try:
            status, body = http_json(f"{base}/v1/models", api_key=key, timeout=2.0)
            if status == 200 and isinstance(body, dict):
                models = body.get("data") or []
                if models:
                    model_id = str(models[0].get("id") or "")
                    if model_id:
                        return model_id
        except Exception as exc:  # noqa: BLE001 - retry until timeout
            last_err = exc
        time.sleep(0.2)
    raise RuntimeError(f"coordinator did not expose /v1/models: {last_err}")


def stop_process(proc: subprocess.Popen, timeout: float = 3.0) -> None:
    if proc.poll() is not None:
        return
    proc.terminate()
    try:
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=timeout)


def tail(path: Path, lines: int = 40) -> str:
    try:
        return "\n".join(path.read_text(errors="replace").splitlines()[-lines:])
    except OSError:
        return "<log unavailable>"


def chat_body(model_id: str, prompt: str, max_tokens: int) -> dict:
    return {
        "model": model_id,
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": max_tokens,
        "temperature": 0,
    }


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
        eprint("this test is the Phase 2.3 two-node case; use --workers 2")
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
        print("api key: ephemeral 0600 file (contents never printed)")
        print("command:", [
            str(llama), "-m", str(model),
            "--rpc", ",".join(f"127.0.0.1:{p}" for p in rpc_ports),
            "--tensor-split", split,
            "--host", "127.0.0.1", "--port", str(coord_port),
            "--api-key-file", "<tmp>/api_key",
            "--ctx-size", str(args.ctx_size),
            "--verbose",
        ])
        return 0

    work = Path(tempfile.mkdtemp(prefix="mf-authz-"))
    key = secrets.token_hex(24)
    wrong_key = "wrong_" + secrets.token_hex(16)
    key_path = work / "api_key"
    key_path.write_text(key + "\n")
    os.chmod(key_path, 0o600)

    procs: list[tuple[subprocess.Popen, object]] = []
    logs: dict[str, Path] = {}
    checks: list[tuple[str, bool, str]] = []

    def record(name: str, ok: bool, detail: str) -> None:
        checks.append((name, ok, detail))

    def expect_chat(label: str, status: int, body: object, expected: int) -> str:
        detail = f"HTTP {status}"
        if isinstance(body, dict):
            err = body.get("error")
            if isinstance(err, dict):
                detail += f" error.code={err.get('code')}"
        if status != expected:
            record(label, False, f"{detail}, expected {expected}")
            return ""
        if expected == 200:
            content = ""
            if isinstance(body, dict):
                choices = body.get("choices") or [{}]
                message = choices[0].get("message") or {}
                content = str(message.get("content") or "")
            if not content.strip():
                record(label, False, f"{detail} but empty content")
                return ""
            record(label, True, f"{detail}, content={content.strip()[:80]!r}")
            return content
        record(label, True, f"{detail} (auth rejected)")
        return ""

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
                        "-m", str(model),
                        "--rpc",
                        ",".join(f"127.0.0.1:{port}" for port in rpc_ports),
                        "--tensor-split",
                        split,
                        "--host",
                        "127.0.0.1",
                        "--port",
                        str(coord_port),
                        "--api-key-file",
                        str(key_path),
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
            model_id = wait_ready(base, key, timeout=args.timeout)
        except Exception as exc:  # noqa: BLE001 - report logs and exit
            failure = str(exc)
            raise RuntimeError(failure) from exc

        payload = chat_body(model_id, args.prompt, args.max_tokens)
        chat_timeout = min(60.0, max(10.0, args.timeout / 3))

        # Control: the request itself is valid, proven by the 200 below.
        status, body = http_json(
            f"{base}/v1/chat/completions", payload, api_key=None, timeout=chat_timeout
        )
        expect_chat("chat, no key", status, body, CHAT_NO_KEY_EXPECTED)

        status, body = http_json(
            f"{base}/v1/chat/completions", payload, api_key=wrong_key, timeout=chat_timeout
        )
        expect_chat("chat, wrong key", status, body, CHAT_WRONG_KEY_EXPECTED)

        status, body = http_json(
            f"{base}/v1/chat/completions", payload, api_key=key, timeout=chat_timeout
        )
        content = expect_chat("chat, correct key", status, body, CHAT_VALID_KEY_EXPECTED)
        if content:
            usage = body.get("usage") if isinstance(body, dict) else None
            record(
                "chat, correct key usage",
                isinstance(usage, dict) and bool(usage.get("total_tokens")),
                f"usage={usage}",
            )

        # /health is a liveness probe. Observed: unauthenticated in this build,
        # including with a wrong key, so it must not be treated as an auth oracle.
        for label, key_arg in (
            ("/health, no key", None),
            ("/health, wrong key", wrong_key),
            ("/health, correct key", key),
        ):
            status, body = http_json(f"{base}/health", api_key=key_arg, timeout=5.0)
            ok_body = (
                status == HEALTH_EXPECTED
                and isinstance(body, dict)
                and body.get("status") == "ok"
            )
            record(label, ok_body, f"HTTP {status}, body={body!r}"[:200])

        ok = all(passed for _, passed, _ in checks)
        if ok:
            print("PASS two-node API-key authz")
            print(f"  model: {model}")
            print(f"  coordinator: {base}")
            print("  rpc workers: " + ", ".join(f"127.0.0.1:{p}" for p in rpc_ports))
            print(f"  tensor-split: {split}")
            print(f"  api key: ephemeral 0600 file (not printed, not stored in repo)")
        else:
            print("FAIL two-node API-key authz")
        for name, passed, detail in checks:
            print(f"  [{'PASS' if passed else 'FAIL'}] {name}: {detail}")
        if not ok:
            print("--- coordinator log (tail) ---", file=sys.stderr)
            print(tail(coord_log, 60), file=sys.stderr)
            for name in ("rpc-1", "rpc-2"):
                if name in logs:
                    print(f"--- {name} log (tail) ---", file=sys.stderr)
                    print(tail(logs[name], 30), file=sys.stderr)
            return 3
        return 0
    except Exception as exc:  # noqa: BLE001 - CLI boundary
        failure = str(exc)
        eprint(f"FAIL: {failure}")
        if "coord" in logs:
            eprint("--- coordinator log (tail) ---")
            print(tail(logs["coord"], 80), file=sys.stderr)
        for name in ("rpc-1", "rpc-2"):
            if name in logs:
                eprint(f"--- {name} log (tail) ---")
                print(tail(logs[name], 40), file=sys.stderr)
        return 3 if failure.startswith(("chat", "coordinator", "no layer", "missing")) else 2
    finally:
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
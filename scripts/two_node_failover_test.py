#!/usr/bin/env python3
"""Phase 2.2: kill one RPC worker mid-request and check failover behavior.

The test starts the same two-worker split as the Phase 2.1 harness, sends a
generation that outlives the kill delay, SIGKILLs one worker, and requires a
clean outcome: the request completes (fallback/success) or returns an HTTP 5xx
JSON error while the coordinator stays alive. A coordinator crash, client hang,
or opaque connection reset is a failure.

This is a loopback test, not a LAN/GPU test.
"""

from __future__ import annotations

import argparse
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from two_node_split_harness import (  # noqa: E402
    free_port,
    http_json,
    resolve_binary,
    resolve_model,
    stop_process,
    wait_port,
    wait_ready,
)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", help="path to a small GGUF")
    parser.add_argument("--llama-server", help="path to llama-server")
    parser.add_argument("--rpc-server", help="path to ggml-rpc-server")
    parser.add_argument("--kill-delay", type=float, default=0.15)
    parser.add_argument("--request-timeout", type=float, default=15.0)
    parser.add_argument("--keep-logs", action="store_true")
    args = parser.parse_args()

    model = resolve_model(args.model)
    llama = resolve_binary(args.llama_server, ("~/.local/llama/src/build/bin/llama-server", "~/Ghostlink/bin/llama-server"))
    rpc = resolve_binary(args.rpc_server, ("~/.local/llama/src/build/bin/ggml-rpc-server",))
    if model is None or llama is None or rpc is None:
        print("FAIL: missing model/binary", file=sys.stderr)
        return 2

    work = Path(tempfile.mkdtemp(prefix="mf-failover-"))
    workers: list[subprocess.Popen] = []
    files: list[object] = []
    coord: subprocess.Popen | None = None
    coord_log: Path | None = None
    ok = False
    reason = ""
    try:
        ports = [free_port(), free_port()]
        for index, port in enumerate(ports, 1):
            log = open(work / f"rpc-{index}.log", "wb")
            files.append(log)
            workers.append(subprocess.Popen(
                [str(rpc), "-H", "127.0.0.1", "-p", str(port)],
                stdout=log, stderr=subprocess.STDOUT,
            ))
        for port in ports:
            if not wait_port(port, 5.0):
                reason = f"RPC worker {port} did not start"
                raise RuntimeError(reason)

        coord_log = work / "coord.log"
        coord_file = open(coord_log, "wb")
        files.append(coord_file)
        coord_port = free_port()
        coord = subprocess.Popen(
            [
                str(llama), "-m", str(model),
                "--rpc", f"127.0.0.1:{ports[0]},127.0.0.1:{ports[1]}",
                "--tensor-split", "1,1,1",
                "--host", "127.0.0.1", "--port", str(coord_port),
                "--ctx-size", "128",
            ],
            stdout=coord_file, stderr=subprocess.STDOUT,
        )
        base = f"http://127.0.0.1:{coord_port}"
        model_id = wait_ready(base, timeout=60.0)

        result: dict[str, object] = {}
        done = threading.Event()

        def call():
            try:
                status, body = http_json(
                    f"{base}/v1/chat/completions",
                    {
                        "model": model_id,
                        "messages": [{"role": "user", "content": "Write a long detailed story about a lighthouse keeper."}],
                        "max_tokens": 512,
                        "temperature": 0,
                    },
                    timeout=20.0,
                )
                result["status"] = status
                result["content"] = body.get("choices", [{}])[0].get("message", {}).get("content", "")
                result["usage"] = body.get("usage")
            except Exception as exc:  # noqa: BLE001 - report the transport outcome
                result["error"] = repr(exc)
            finally:
                done.set()

        thread = threading.Thread(target=call, daemon=True)
        thread.start()
        time.sleep(args.kill_delay)

        if done.is_set():
            reason = "request completed before the worker kill; use a slower model or lower --kill-delay"
            raise RuntimeError(reason)

        print(f"killing RPC worker 127.0.0.1:{ports[0]} (pid {workers[0].pid})")
        os.kill(workers[0].pid, signal.SIGKILL)

        finished = done.wait(timeout=args.request_timeout)
        coord_exit = coord.poll() if coord is not None else None
        if not finished:
            reason = f"request did not finish within {args.request_timeout:.0f}s (possible hang)"
        elif coord_exit is not None and coord_exit < 0:
            reason = f"coordinator crashed with signal {-coord_exit} after worker kill"
        elif coord_exit not in (None, 0):
            reason = f"coordinator exited with status {coord_exit} after worker kill"
        elif "error" in result:
            error = str(result["error"])
            if "RemoteDisconnected" in error or "Connection reset" in error:
                reason = f"opaque client disconnect: {error}"
            else:
                reason = f"request failed: {error}"
        elif int(result.get("status", 0)) >= 500:
            # A clean HTTP 5xx is acceptable only if the coordinator is still alive.
            if coord_exit is not None:
                reason = f"HTTP 5xx but coordinator exited with {coord_exit}"
            else:
                ok = True
                print("PASS clean failover error")
                print(f"  worker killed: 127.0.0.1:{ports[0]}")
                print(f"  coordinator: alive (pid {coord.pid})")
                print(f"  response: HTTP {result.get('status')}")
                print(f"  body: {str(result.get('content') or result.get('error'))[:300]}")
                return 0
        else:
            ok = True
            print("PASS request survived worker loss")
            print(f"  worker killed: 127.0.0.1:{ports[0]}")
            print(f"  coordinator: alive (pid {coord.pid})")
            print(f"  content: {str(result.get('content', ''))[:200]}")
            return 0

        if not ok:
            print(f"FAIL: {reason}", file=sys.stderr)
            print(f"  coordinator exit: {coord_exit}", file=sys.stderr)
            print(f"  result: {result}", file=sys.stderr)
            if coord_log is not None:
                print("--- coordinator log (tail) ---", file=sys.stderr)
                print("\n".join(coord_log.read_text(errors="replace").splitlines()[-80:]), file=sys.stderr)
            for index, worker in enumerate(workers, 1):
                log = work / f"rpc-{index}.log"
                if log.exists():
                    print(f"--- rpc-{index} log (tail) ---", file=sys.stderr)
                    print("\n".join(log.read_text(errors="replace").splitlines()[-40:]), file=sys.stderr)
            return 1
    except Exception as exc:  # noqa: BLE001 - CLI boundary
        print(f"FAIL: {exc}", file=sys.stderr)
        if coord_log is not None and coord_log.exists():
            print("--- coordinator log (tail) ---", file=sys.stderr)
            print("\n".join(coord_log.read_text(errors="replace").splitlines()[-80:]), file=sys.stderr)
        return 1
    finally:
        procs = workers + ([coord] if coord is not None else [])
        for proc in reversed(procs):
            stop_process(proc)
        for log_file in files:
            try:
                log_file.close()  # type: ignore[attr-defined]
            except Exception:  # noqa: BLE001
                pass
        if ok or args.keep_logs:
            print(f"logs: {work}")
        else:
            # Keep logs for the failure path; remove only on success.
            if not ok:
                print(f"logs: {work}")


if __name__ == "__main__":
    raise SystemExit(main())
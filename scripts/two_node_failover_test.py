#!/usr/bin/env python3
"""Phase 2.2: worker failover for the two-worker split test.

Default mode runs a loopback supervisor/gateway in front of the two RPC workers
and the coordinator. It sends a generation that outlives the kill delay,
SIGKILLs one RPC worker, and requires:

  * the in-flight request gets a clear JSON 503 (or completes, if the stack
    falls back) instead of an opaque connection reset or a coordinator SIGABRT;
  * the supervisor stays alive and recovers by replacing the worker and the
    coordinator (this llama.cpp build has no RPC hot-reload and aborts the
    coordinator when an RPC backend dies mid-request);
  * a follow-up request through the gateway succeeds.

--mode raw preserves the previous direct-coordinator scenario. On this
llama.cpp build the coordinator aborts with SIGABRT (-6) when a worker dies
mid-request and the client gets RemoteDisconnected, so raw mode exits 1 with
the expected red. It demonstrates the bug; it is not the default gate.
--raw-attempts N runs N direct-coordinator attempts and aggregates whether the
coordinator aborted or the client only saw an opaque disconnect.

This is a loopback test, not a LAN/GPU test.
"""

from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from urllib import error, request

sys.path.insert(0, str(Path(__file__).resolve().parent))
from two_node_split_harness import (  # noqa: E402
    free_port,
    resolve_binary,
    resolve_model,
    stop_process,
    wait_port,
    wait_ready,
)

SUPERVISOR = Path(__file__).resolve().parent / "failover_supervisor.py"
ACCEPTED_503_CODES = {
    "rpc_failover",
    "rpc_failover_in_progress",
    "rpc_upstream_error",
    "rpc_worker_unavailable",
}


def parse_json(raw: bytes) -> dict:
    try:
        return json.loads(raw or b"{}")
    except Exception:  # noqa: BLE001 - preserve the raw body for diagnostics
        return {"raw": raw.decode(errors="replace")}


def http_status(url: str, payload: dict | None = None, timeout: float = 5.0) -> tuple[int, dict]:
    """HTTP request that returns (status, parsed body) instead of raising on 4xx/5xx."""
    data = None if payload is None else json.dumps(payload).encode()
    req = request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json"} if data is not None else {},
        method="POST" if data is not None else "GET",
    )
    try:
        with request.urlopen(req, timeout=timeout) as resp:
            return resp.status, parse_json(resp.read())
    except error.HTTPError as exc:
        return exc.code, parse_json(exc.read())


def wait_status(path: Path, timeout: float) -> dict:
    deadline = time.monotonic() + timeout
    last: dict | None = None
    while time.monotonic() < deadline:
        try:
            data = json.loads(path.read_text())
            if data.get("workers") and data.get("coordinator", {}).get("pid"):
                return data
            last = data
        except Exception:  # noqa: BLE001 - not written yet
            pass
        time.sleep(0.05)
    raise RuntimeError(f"supervisor status file was not ready: {last}")


def log_tail(path: Path, lines: int = 40) -> str:
    if not path.exists():
        return "(missing)"
    return "\n".join(path.read_text(errors="replace").splitlines()[-lines:])


def chat_payload(model_id: str, max_tokens: int) -> dict:
    return {
        "model": model_id,
        "messages": [{"role": "user", "content": "Write a long detailed story about a lighthouse keeper."}],
        "max_tokens": max_tokens,
        "temperature": 0,
    }


def run_supervisor(args: argparse.Namespace, work: Path) -> int:
    gateway_port = args.gateway_port or free_port()
    status_path = work / "supervisor-status.json"
    supervisor_log = work / "supervisor.log"
    cmd = [
        sys.executable,
        str(SUPERVISOR),
        "--model",
        str(args.model),
        "--llama-server",
        str(args.llama),
        "--rpc-server",
        str(args.rpc),
        "--gateway-port",
        str(gateway_port),
        "--status-file",
        str(status_path),
        "--log-dir",
        str(work / "supervisor-logs"),
        "--tensor-split",
        "1,1,1",
        "--ctx-size",
        "128",
    ]
    log_file = open(supervisor_log, "wb")
    proc = subprocess.Popen(cmd, stdout=log_file, stderr=subprocess.STDOUT)
    base = f"http://127.0.0.1:{gateway_port}"
    ok = False
    reason = ""
    try:
        deadline = time.monotonic() + args.startup_timeout
        ready = False
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                raise RuntimeError(
                    f"supervisor exited during startup with {proc.returncode}\n{log_tail(supervisor_log, 60)}"
                )
            try:
                status_code, body = http_status(f"{base}/health", timeout=1.0)
            except Exception:  # noqa: BLE001 - gateway may not be bound yet
                time.sleep(0.1)
                continue
            if status_code == 200 and body.get("status") == "ok":
                ready = True
                break
            time.sleep(0.1)
        if not ready:
            raise RuntimeError("supervisor gateway did not become ready\n" + log_tail(supervisor_log, 60))

        status = wait_status(status_path, 10.0)
        status_code, models = http_status(f"{base}/v1/models", timeout=5.0)
        if status_code != 200 or not (models.get("data") or []):
            raise RuntimeError(f"gateway /v1/models did not list a model: HTTP {status_code} {models}")
        model_id = str(models["data"][0]["id"])
        payload = chat_payload(model_id, args.max_tokens)

        result: dict = {}
        done = threading.Event()
        kill_delay = args.kill_delay

        def call():
            try:
                status_code, body = http_status(
                    f"{base}/v1/chat/completions", payload, timeout=args.request_timeout
                )
                result["status"] = status_code
                result["body"] = body
                result["content"] = (body.get("choices") or [{}])[0].get("message", {}).get("content", "")
            except Exception as exc:  # noqa: BLE001 - report the transport outcome
                result["error"] = repr(exc)
            finally:
                done.set()

        attempt = 0
        while True:
            attempt += 1
            result.clear()
            done.clear()
            thread = threading.Thread(target=call, daemon=True)
            thread.start()
            time.sleep(kill_delay)
            if not done.is_set():
                break
            if attempt >= 3:
                raise RuntimeError(
                    "request completed before the worker kill in every attempt; "
                    "increase --max-tokens or lower --kill-delay"
                )
            kill_delay = max(0.05, kill_delay / 2)
            print(f"note: request completed before the kill; retrying with kill delay {kill_delay:.2f}s")

        worker = status["workers"][args.kill_worker - 1]
        print(f"killing RPC worker 127.0.0.1:{worker['port']} (pid {worker['pid']})")
        os.kill(worker["pid"], signal.SIGKILL)

        finished = done.wait(timeout=args.request_timeout)
        supervisor_alive = proc.poll() is None
        if not finished:
            reason = f"in-flight request did not finish within {args.request_timeout:.0f}s (possible hang)"
        elif result.get("error"):
            reason = f"in-flight request failed with a transport error: {result['error']}"
        else:
            code = int(result.get("status", 0))
            body = result.get("body") or {}
            error_obj = body.get("error") or {}
            code_value = error_obj.get("code")
            if code == 200:
                print("in-flight request completed (fallback/success)")
            elif code == 503 and code_value in ACCEPTED_503_CODES:
                print(f"in-flight request rejected with clear HTTP 503 code={code_value}")
            else:
                reason = (
                    f"in-flight response was HTTP {code} (error code {code_value}); "
                    "expected a clear JSON 503 or a completed 200"
                )
            if not supervisor_alive and not reason:
                reason = "supervisor exited during failover"

        if reason:
            print(f"FAIL: {reason}", file=sys.stderr)
            print(f"  supervisor exit: {proc.poll()}", file=sys.stderr)
            print(f"  result: {result}", file=sys.stderr)
            print("--- supervisor log (tail) ---", file=sys.stderr)
            print(log_tail(supervisor_log, 80), file=sys.stderr)
            return 1

        # The in-flight request is resolved; now wait for the replacement stack.
        recovery_start = time.monotonic()
        recovered = False
        rec_deadline = recovery_start + args.recovery_timeout
        while time.monotonic() < rec_deadline:
            try:
                status_code, body = http_status(f"{base}/health", timeout=2.0)
            except Exception:  # noqa: BLE001 - gateway may be restarting
                time.sleep(0.1)
                continue
            if status_code == 200 and body.get("status") == "ok":
                recovered = True
                break
            time.sleep(0.1)
        if not recovered:
            reason = f"supervisor did not become healthy again within {args.recovery_timeout:.0f}s"
            print(f"FAIL: {reason}", file=sys.stderr)
            print(f"  supervisor exit: {proc.poll()}", file=sys.stderr)
            print("--- supervisor log (tail) ---", file=sys.stderr)
            print(log_tail(supervisor_log, 100), file=sys.stderr)
            return 1
        recovery_seconds = time.monotonic() - recovery_start

        status_code, body = http_status(
            f"{base}/v1/chat/completions", payload, timeout=args.request_timeout
        )
        if status_code != 200:
            reason = f"follow-up request after recovery returned HTTP {status_code}: {body}"
            print(f"FAIL: {reason}", file=sys.stderr)
            print("--- supervisor log (tail) ---", file=sys.stderr)
            print(log_tail(supervisor_log, 100), file=sys.stderr)
            return 1
        content = (body.get("choices") or [{}])[0].get("message", {}).get("content", "")
        if not content.strip():
            reason = "follow-up request after recovery returned empty content"
            print(f"FAIL: {reason}", file=sys.stderr)
            return 1

        after = wait_status(status_path, 5.0)
        if after["state"] != "healthy":
            reason = f"supervisor status is {after['state']!r} after recovery"
            print(f"FAIL: {reason}", file=sys.stderr)
            return 1
        if after["coordinator"]["pid"] == status["coordinator"]["pid"]:
            reason = "coordinator was not replaced after the worker loss"
            print(f"FAIL: {reason}", file=sys.stderr)
            return 1
        if after["workers"][args.kill_worker - 1]["pid"] == worker["pid"]:
            reason = f"worker {args.kill_worker} was not replaced after the SIGKILL"
            print(f"FAIL: {reason}", file=sys.stderr)
            return 1
        if len(after["workers"]) != 2:
            reason = f"expected 2 workers after recovery, found {len(after['workers'])}"
            print(f"FAIL: {reason}", file=sys.stderr)
            return 1

        ok = True
        print("PASS supervisor failover (default)")
        print(f"  gateway: {base}")
        print(f"  killed worker: 127.0.0.1:{worker['port']} (pid {worker['pid']}, SIGKILL)")
        print(f"  in-flight response: HTTP {result.get('status')} code={(result.get('body') or {}).get('error', {}).get('code')}")
        print(f"  supervisor: alive (pid {proc.pid}), recoveries={after['recoveries']}")
        print(
            "  replaced: "
            f"coordinator {status['coordinator']['pid']} -> {after['coordinator']['pid']}, "
            f"worker {args.kill_worker} {worker['pid']} -> {after['workers'][args.kill_worker - 1]['pid']}"
        )
        print(f"  recovery time: {recovery_seconds:.2f}s")
        print(f"  follow-up: HTTP {status_code}, {len(content)} chars")
        print(f"  content: {content[:200]}")
        return 0
    except Exception as exc:  # noqa: BLE001 - CLI boundary
        print(f"FAIL: {exc}", file=sys.stderr)
        print("--- supervisor log (tail) ---", file=sys.stderr)
        print(log_tail(supervisor_log, 100), file=sys.stderr)
        return 1
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5.0)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5.0)
        log_file.close()
        print(f"logs: {work}")


def run_raw_attempt(args: argparse.Namespace, work: Path) -> tuple[int, bool, bool]:
    """One direct-coordinator attempt. Returns (exit, coordinator_aborted, opaque_disconnect)."""
    ports = [free_port(), free_port()]
    workers: list[subprocess.Popen] = []
    files: list[object] = []
    coord: subprocess.Popen | None = None
    coord_log: Path | None = None
    clean = False
    aborted = False
    opaque = False
    reason = ""
    try:
        for index, port in enumerate(ports, 1):
            log = open(work / f"rpc-{index}.log", "wb")
            files.append(log)
            workers.append(
                subprocess.Popen(
                    [str(args.rpc), "-H", "127.0.0.1", "-p", str(port)],
                    stdout=log,
                    stderr=subprocess.STDOUT,
                )
            )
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
                str(args.llama),
                "-m",
                str(args.model),
                "--rpc",
                f"127.0.0.1:{ports[0]},127.0.0.1:{ports[1]}",
                "--tensor-split",
                "1,1,1",
                "--host",
                "127.0.0.1",
                "--port",
                str(coord_port),
                "--ctx-size",
                "128",
            ],
            stdout=coord_file,
            stderr=subprocess.STDOUT,
        )
        base = f"http://127.0.0.1:{coord_port}"
        model_id = wait_ready(base, timeout=60.0)
        payload = chat_payload(model_id, args.max_tokens)

        result: dict = {}
        done = threading.Event()
        kill_delay = args.kill_delay

        def call():
            try:
                status_code, body = http_status(
                    f"{base}/v1/chat/completions", payload, timeout=args.request_timeout
                )
                result["status"] = status_code
                result["body"] = body
                result["content"] = (body.get("choices") or [{}])[0].get("message", {}).get("content", "")
            except Exception as exc:  # noqa: BLE001 - report the transport outcome
                result["error"] = repr(exc)
            finally:
                done.set()

        attempt = 0
        while True:
            attempt += 1
            result.clear()
            done.clear()
            thread = threading.Thread(target=call, daemon=True)
            thread.start()
            time.sleep(kill_delay)
            if not done.is_set():
                break
            if attempt >= 3:
                reason = (
                    "request completed before the worker kill in every attempt; "
                    "increase --max-tokens or lower --kill-delay"
                )
                raise RuntimeError(reason)
            kill_delay = max(0.05, kill_delay / 2)
            print(f"note: request completed before the kill; retrying with kill delay {kill_delay:.2f}s")

        print(f"killing RPC worker 127.0.0.1:{ports[args.kill_worker - 1]} (pid {workers[args.kill_worker - 1].pid})")
        os.kill(workers[args.kill_worker - 1].pid, signal.SIGKILL)

        finished = done.wait(timeout=args.request_timeout)
        coord_exit = coord.poll() if coord is not None else None
        if not finished:
            print(f"RAW MODE: request did not finish within {args.request_timeout:.0f}s (possible hang)")
            print(f"  client result: {result}")
        elif coord_exit is not None and coord_exit < 0:
            print("RAW MODE (expected red): llama.cpp coordinator died from a signal after the worker kill")
            print(f"  coordinator exit: {-coord_exit} (signal {-coord_exit})")
            print(f"  worker killed: 127.0.0.1:{ports[args.kill_worker - 1]} (pid {workers[args.kill_worker - 1].pid})")
            print(f"  client result: {result}")
            print(
                "  this is the coordinator abort the supervisor avoids; raw mode exits 1 by design"
            )
            aborted = True
        elif coord_exit not in (None, 0):
            print(f"RAW MODE: coordinator exited with status {coord_exit} after the worker kill")
            print(f"  client result: {result}")
        elif "error" in result:
            print("RAW MODE: coordinator stayed alive but the client saw a transport error")
            print(f"  client result: {result}")
            opaque = True
        else:
            print("RAW MODE: coordinator survived and the request completed/errored cleanly")
            print(f"  client result: HTTP {result.get('status')}")
            clean = True
        if not clean:
            print(f"  coordinator exit: {coord_exit}", file=sys.stderr)
            print("--- coordinator log (tail) ---", file=sys.stderr)
            print(log_tail(coord_log, 60), file=sys.stderr)
        if aborted:
            return 1, True, False
        if opaque:
            return 1, False, True
        if clean:
            return 0, False, False
        return 1, False, False
    except Exception as exc:  # noqa: BLE001 - CLI boundary
        print(f"FAIL: {exc}", file=sys.stderr)
        if coord_log is not None and coord_log.exists():
            print("--- coordinator log (tail) ---", file=sys.stderr)
            print(log_tail(coord_log, 80), file=sys.stderr)
        return 1, False, False
    finally:
        procs = workers + ([coord] if coord is not None else [])
        for proc in reversed(procs):
            stop_process(proc)
        for log_file in files:
            try:
                log_file.close()  # type: ignore[attr-defined]
            except Exception:  # noqa: BLE001
                pass
        print(f"logs: {work}")


def run_raw(args: argparse.Namespace, work_root: Path) -> int:
    """Direct coordinator, no gateway. Runs several attempts and aggregates the red."""
    attempts = args.raw_attempts
    aborted = opaque = clean = 0
    for attempt in range(1, attempts + 1):
        work = work_root / f"attempt-{attempt}"
        work.mkdir(parents=True, exist_ok=True)
        print(f"--- raw attempt {attempt}/{attempts} ---")
        code, is_aborted, is_opaque = run_raw_attempt(args, work)
        if is_aborted:
            aborted += 1
        elif is_opaque:
            opaque += 1
        else:
            clean += 1
        print(f"raw attempt {attempt} result: exit={code} aborted={is_aborted} opaque={is_opaque}")
    if aborted:
        print(f"RAW MODE (expected red): coordinator SIGABRT in {aborted}/{attempts} attempts; raw exits 1 by design")
        return 1
    if opaque:
        print(f"RAW MODE (expected red): opaque client disconnect with the coordinator alive in {opaque}/{attempts} attempts; no SIGABRT this run")
        return 1
    print(f"RAW MODE: all {attempts} attempts clean; this build did not reproduce the abort")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", help="path to a small GGUF")
    parser.add_argument("--llama-server", help="path to llama-server")
    parser.add_argument("--rpc-server", help="path to ggml-rpc-server")
    parser.add_argument(
        "--mode",
        choices=("supervisor", "raw"),
        default="supervisor",
        help="supervisor (default, passes) or direct coordinator (raw, expected red)",
    )
    parser.add_argument("--gateway-port", type=int, default=0, help="gateway port for supervisor mode (0: free)")
    parser.add_argument("--kill-delay", type=float, default=0.25)
    parser.add_argument("--kill-worker", type=int, default=1, choices=(1, 2), help="RPC worker index to SIGKILL (1 or 2)")
    parser.add_argument("--raw-attempts", type=int, default=1, help="raw-mode attempts before reporting the aggregate red (1: single SIGABRT demo)")
    parser.add_argument("--max-tokens", type=int, default=1024)
    parser.add_argument("--request-timeout", type=float, default=30.0)
    parser.add_argument("--recovery-timeout", type=float, default=30.0)
    parser.add_argument("--startup-timeout", type=float, default=60.0)
    parser.add_argument("--keep-logs", action="store_true")
    args = parser.parse_args()

    model = resolve_model(args.model)
    llama = resolve_binary(
        args.llama_server,
        ("~/.local/llama/src/build/bin/llama-server", "~/Ghostlink/bin/llama-server"),
    )
    rpc = resolve_binary(args.rpc_server, ("~/.local/llama/src/build/bin/ggml-rpc-server",))
    if model is None or llama is None or rpc is None:
        print("FAIL: missing model/binary", file=sys.stderr)
        return 2
    args.model = str(model)
    args.llama = str(llama)
    args.rpc = str(rpc)

    work = Path(tempfile.mkdtemp(prefix="mf-failover-"))
    if args.mode == "raw":
        return run_raw(args, work)
    return run_supervisor(args, work)


if __name__ == "__main__":
    raise SystemExit(main())
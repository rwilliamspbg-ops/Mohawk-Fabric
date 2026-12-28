#!/usr/bin/env python3
"""Smoke-test the packaged Gateway against the mock inference worker.

Starts a mock worker, the control plane, and the Gateway from binaries in
--bin-dir (default: the repo build output or release tarball contents), then
checks the full client path:

  GET  /health, /version                (no auth)
  GET  /v1/models                       (401 without a key, 200 with one)
  POST /api/nodes                       (register the mock worker, key + admin)
  POST /api/models                      (register the model, key + admin)
  GET  /v1/models                       (model listed with a key)
  POST /v1/chat/completions             (fake-worker completion through Gateway)

Exit 0 only if every assertion passes. No model weights, no real inference:
the worker is the deterministic OpenAI-shaped mock stub.
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]


def free_port() -> int:
    import socket

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def request(url: str, method: str = "GET", payload: dict | None = None, headers: dict | None = None, timeout: float = 10.0):
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers=headers or {})
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8", "replace")
            try:
                return resp.status, json.loads(body)
            except json.JSONDecodeError:
                return resp.status, body
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")
        try:
            return exc.code, json.loads(body)
        except json.JSONDecodeError:
            return exc.code, body


def wait_for(url: str, deadline: float, headers: dict | None = None) -> None:
    last = None
    while time.time() < deadline:
        try:
            status, _ = request(url, headers=headers or {}, timeout=1.0)
            if status < 500:
                return
            last = status
        except Exception as exc:  # noqa: BLE001
            last = exc
        time.sleep(0.2)
    raise SystemExit(f"timeout waiting for {url} (last: {last})")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--bin-dir", default=None, help="directory containing mohawk-control-plane and mohawk-gateway")
    parser.add_argument(
        "--mock-worker",
        default=None,
        help="path to the mock worker (default: deploy/mock-worker/main.py next to this script)",
    )
    parser.add_argument("--expect-version", default="1.0.0")
    parser.add_argument("--skip-register", action="store_true", help="assume the worker/model are already registered")
    args = parser.parse_args()

    bin_dir = Path(args.bin_dir) if args.bin_dir else None
    if bin_dir is None:
        # Prefer a release tarball layout, then the repo build output.
        for candidate in (
            REPO / "control-plane" / "tmp",
            REPO / "release" / "1.0.0" / "bin",
        ):
            if (candidate / "mohawk-gateway").exists() and (candidate / "mohawk-control-plane").exists():
                bin_dir = candidate
                break
    if bin_dir is None:
        print("error: no binaries found; pass --bin-dir or run make gateway / make package first", file=sys.stderr)
        return 2

    control_plane = bin_dir / "mohawk-control-plane"
    gateway = bin_dir / "mohawk-gateway"
    for binary in (control_plane, gateway):
        if not binary.exists():
            print(f"error: missing {binary}", file=sys.stderr)
            return 2

    api_key = secrets.token_urlsafe(24)
    admin_key = secrets.token_urlsafe(24)
    headers = {"X-API-Key": api_key, "X-Admin-Key": admin_key}
    tmp = Path(tempfile.mkdtemp(prefix="mf-gateway-smoke-"))
    processes: list[subprocess.Popen] = []

    def start(cmd: list[str], env: dict) -> subprocess.Popen:
        merged = os.environ.copy()
        merged.update({k: str(v) for k, v in env.items()})
        proc = subprocess.Popen(cmd, env=merged, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        processes.append(proc)
        return proc

    try:
        worker_port = free_port()
        cp_port = free_port()
        gw_port = free_port()

        mock_worker = Path(args.mock_worker) if args.mock_worker else REPO / "deploy" / "mock-worker" / "main.py"
        if not mock_worker.exists():
            print(f"error: mock worker not found: {mock_worker}", file=sys.stderr)
            return 2

        start(
            [sys.executable, str(mock_worker), "--host", "127.0.0.1", "--port", str(worker_port)],
            {},
        )
        start(
            [str(control_plane)],
            {"CONTROL_PLANE_ADDR": f"127.0.0.1:{cp_port}"},
        )
        start(
            [str(gateway)],
            {
                "GATEWAY_ADDR": f"127.0.0.1:{gw_port}",
                "GATEWAY_API_KEYS": api_key,
                "GATEWAY_ADMIN_KEY": admin_key,
                "GATEWAY_CONTROL_PLANE_URL": f"http://127.0.0.1:{cp_port}",
                "GATEWAY_AUDIT_LOG": str(tmp / "audit.jsonl"),
            },
        )

        base = f"http://127.0.0.1:{gw_port}"
        wait_for(f"{base}/health", time.time() + 20)
        wait_for(f"http://127.0.0.1:{cp_port}/health", time.time() + 20)
        wait_for(f"http://127.0.0.1:{worker_port}/health", time.time() + 20)

        failures: list[str] = []

        def check(name: str, condition: bool, detail: str = "") -> None:
            if condition:
                print(f"PASS: {name}")
            else:
                failures.append(name)
                print(f"FAIL: {name} {detail}", file=sys.stderr)

        status, health = request(f"{base}/health")
        check("gateway /health 200 ok", status == 200 and isinstance(health, dict) and health.get("status") == "ok", str(health))
        check(
            "gateway /health version stamped",
            isinstance(health, dict) and health.get("version") == args.expect_version,
            str(health),
        )

        status, version = request(f"{base}/version")
        check(
            "gateway /version 1.0.0",
            status == 200
            and isinstance(version, dict)
            and version.get("version") == args.expect_version
            and version.get("contract_version") == "1.0.0",
            str(version),
        )

        status, _ = request(f"{base}/v1/models")
        check("gateway /v1/models rejects missing key with 401", status == 401, f"status={status}")

        if not args.skip_register:
            status, node = request(
                f"{base}/api/nodes",
                method="POST",
                payload={
                    "schema": "mohawk.node_manifest",
                    "node_id": "mock-local",
                    "url": f"http://127.0.0.1:{worker_port}",
                    "capabilities": {
                        "os": "linux",
                        "arch": "amd64",
                        "cpu_cores": 2,
                        "ram_bytes": 2_000_000_000,
                        "transports": ["ggml-rpc"],
                        "max_layers": 8,
                        "max_model_bytes": 1_000_000_000,
                    },
                },
                headers=headers,
            )
            check("gateway registers mock worker (POST /api/nodes 201)", status in (200, 201), str(node))

            status, model = request(
                f"{base}/api/models",
                method="POST",
                payload={
                    "model_id": "mock-local",
                    "model_digest": "sha256:1111111111111111111111111111111111111111111111111111111111111111",
                    "total_layers": 8,
                    "weight_bytes": 1_000_000,
                },
                headers=headers,
            )
            check("gateway registers mock model (POST /api/models 201)", status in (200, 201), str(model))

        # The gateway probes workers asynchronously; /ready forces a probe round so
        # placement does not race the worker's first health check.
        wait_for(f"{base}/ready", time.time() + 20)

        status, models = request(f"{base}/v1/models", headers=headers)
        ids = [item.get("id") for item in models.get("data", [])] if isinstance(models, dict) else []
        check("gateway /v1/models 200 with key", status == 200, str(models))
        check("gateway /v1/models lists mock-local", "mock-local" in ids, str(ids))

        status, chat = request(
            f"{base}/v1/chat/completions",
            method="POST",
            payload={
                "model": "mock-local",
                "messages": [{"role": "user", "content": "gateway smoke"}],
                "max_tokens": 32,
                "stream": False,
            },
            headers=headers,
        )
        content = ""
        if isinstance(chat, dict):
            try:
                content = chat["choices"][0]["message"]["content"]
            except (KeyError, IndexError, TypeError):
                content = ""
        if status != 200:
            _, nodes = request(f"{base}/api/nodes", headers=headers)
            _, models = request(f"{base}/api/models", headers=headers)
            print("  debug nodes:", json.dumps(nodes)[:800], file=sys.stderr)
            print("  debug models:", json.dumps(models)[:800], file=sys.stderr)
        check("gateway /v1/chat/completions 200", status == 200, str(chat)[:400])
        check("gateway returns fake-worker completion", "mock-worker echo" in content, repr(content[:200]))

        status, ready = request(f"{base}/ready")
        check("gateway /ready ready with a worker", status == 200 and isinstance(ready, dict) and ready.get("status") == "ok", str(ready))

        if failures:
            print(f"\ngateway smoke FAILED: {len(failures)} assertion(s)", file=sys.stderr)
            for name in failures:
                print(f"  - {name}", file=sys.stderr)
            return 1
        print("\ngateway smoke PASSED: health, version, auth, registration, models, chat completion, readiness")
        return 0
    finally:
        for proc in reversed(processes):
            proc.terminate()
        for proc in processes:
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
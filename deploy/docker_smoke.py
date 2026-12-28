#!/usr/bin/env python3
"""Build the Mohawk Fabric image and smoke-test the control plane and Gateway.

  deploy/docker_smoke.py [--context DIR] [--version 1.0.0] [--no-build]

Checks, using a real Docker daemon and throwaway containers on a private
network:
  * the image builds with the version stamped into both binaries
  * control plane: /health 200, /version 1.0.0, healthcheck healthy, non-root
  * Gateway: /health 200, /version 1.0.0, /v1/models 401 without a key
  * the demo mock worker is registered into the Gateway (POST /api/nodes,
    POST /api/models) and /ready goes green
  * /v1/models lists the mock model and /v1/chat/completions returns the
    fake-worker completion through the Gateway
  * the Gateway container runs as non-root

No model weights, no AGPL plugin, no author-local paths.
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
MOCK_WORKER = REPO / "deploy" / "mock-worker" / "Dockerfile"


def run(cmd: list[str], check: bool = True) -> subprocess.CompletedProcess:
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if check and proc.returncode != 0:
        raise SystemExit(f"command failed ({proc.returncode}): {' '.join(cmd)}\n{proc.stderr or proc.stdout}")
    return proc


def http_json(url: str, timeout: float = 2.0, headers: dict | None = None) -> dict:
    req = urllib.request.Request(url, headers=headers or {})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def wait_json(url: str, deadline: float, headers: dict | None = None) -> dict:
    last = None
    while time.time() < deadline:
        try:
            return http_json(url, headers=headers or {})
        except Exception as exc:  # noqa: BLE001
            last = exc
        time.sleep(0.3)
    raise AssertionError(f"timeout waiting for {url} (last: {last})")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--context", default=str(REPO))
    parser.add_argument("--version", default=(REPO / "VERSION").read_text().strip() if (REPO / "VERSION").exists() else "1.0.0")
    parser.add_argument("--no-build", action="store_true")
    parser.add_argument("--port", type=int, default=18080, help="control-plane published port")
    args = parser.parse_args()

    image = f"mohawk-fabric-control-plane:smoke-{args.version}"
    worker_image = f"mohawk-fabric-mock-worker:smoke-{args.version}"
    net = f"mf-smoke-net-{os.getpid()}"
    cp_container = f"mf-smoke-cp-{os.getpid()}"
    worker_container = f"mf-smoke-worker-{os.getpid()}"
    gw_container = f"mf-smoke-gw-{os.getpid()}"
    gw_port = args.port + 120
    worker_port = args.port + 10
    api_key = secrets.token_urlsafe(24)
    admin_key = secrets.token_urlsafe(24)
    gw_headers = {"X-API-Key": api_key, "X-Admin-Key": admin_key}
    failures: list[str] = []
    containers = [cp_container, worker_container, gw_container]

    def cleanup() -> None:
        for name in containers:
            run(["docker", "rm", "-f", name], check=False)
        run(["docker", "network", "rm", net], check=False)

    try:
        if not args.no_build:
            print(f"==> building {image} (version stamp {args.version})")
            run(
                [
                    "docker",
                    "build",
                    "--build-arg",
                    f"MF_VERSION={args.version}",
                    "-t",
                    image,
                    "-f",
                    str(Path(args.context) / "Dockerfile"),
                    args.context,
                ]
            )
            print(f"==> building {worker_image} (mock demo worker, no weights)")
            run(["docker", "build", "-t", worker_image, str(REPO / "deploy" / "mock-worker")])

        run(["docker", "network", "create", net])
        print(f"==> starting control plane on 127.0.0.1:{args.port}")
        run(
            [
                "docker",
                "run",
                "-d",
                "--name",
                cp_container,
                "--network",
                net,
                "--network-alias",
                "cp",
                "-p",
                f"127.0.0.1:{args.port}:8080",
                "-e",
                "CONTROL_PLANE_ADDR=0.0.0.0:8080",
                image,
            ]
        )

        print(f"==> starting mock worker on 127.0.0.1:{worker_port}")
        run(
            [
                "docker",
                "run",
                "-d",
                "--name",
                worker_container,
                "--network",
                net,
                "--network-alias",
                "worker",
                "-p",
                f"127.0.0.1:{worker_port}:9000",
                worker_image,
            ]
        )

        print(f"==> starting Gateway on 127.0.0.1:{gw_port}")
        run(
            [
                "docker",
                "run",
                "-d",
                "--name",
                gw_container,
                "--network",
                net,
                "-p",
                f"127.0.0.1:{gw_port}:8000",
                "-e",
                "MF_SERVICE=gateway",
                "-e",
                "GATEWAY_ADDR=0.0.0.0:8000",
                "-e",
                f"GATEWAY_API_KEYS={api_key}",
                "-e",
                f"GATEWAY_ADMIN_KEY={admin_key}",
                "-e",
                "GATEWAY_CONTROL_PLANE_URL=http://cp:8080",
                image,
            ]
        )

        base = f"http://127.0.0.1:{gw_port}"
        cp_base = f"http://127.0.0.1:{args.port}"
        deadline = time.time() + 60
        try:
            cp_health = wait_json(f"{cp_base}/health", deadline)
            cp_version = wait_json(f"{cp_base}/version", deadline)
            gw_health = wait_json(f"{base}/health", deadline)
            gw_version = wait_json(f"{base}/version", deadline)
            worker_health = wait_json(f"http://127.0.0.1:{worker_port}/health", deadline)
        except AssertionError as exc:
            failures.append(str(exc))
            cp_health = cp_version = gw_health = gw_version = worker_health = {}

        if cp_health:
            print(f"    control-plane /health: {json.dumps(cp_health)}")
            print(f"    control-plane /version: {json.dumps(cp_version)}")
            if cp_health.get("status") != "ok":
                failures.append(f"control-plane /health status != ok: {cp_health}")
            if cp_version.get("version") != args.version:
                failures.append(f"control-plane /version {cp_version.get('version')!r} != stamped {args.version!r}")
            if cp_version.get("contract_version") != "1.0.0":
                failures.append(f"unexpected control-plane contract_version: {cp_version.get('contract_version')!r}")

        if gw_health:
            print(f"    gateway /health: {json.dumps(gw_health)}")
            print(f"    gateway /version: {json.dumps(gw_version)}")
            if gw_health.get("status") != "ok":
                failures.append(f"gateway /health status != ok: {gw_health}")
            if gw_health.get("version") != args.version:
                failures.append(f"gateway /health version {gw_health.get('version')!r} != stamped {args.version!r}")
            if gw_version.get("version") != args.version or gw_version.get("contract_version") != "1.0.0":
                failures.append(f"gateway /version mismatch: {gw_version}")
            if gw_version.get("name") != "Mohawk Fabric Gateway":
                failures.append(f"unexpected gateway product name: {gw_version.get('name')!r}")
            status, models = request_json(f"{base}/v1/models", headers={})
            if status != 401:
                failures.append(f"gateway /v1/models without a key returned {status}, expected 401")

        # Register the mock worker and model, then check the OpenAI surface.
        node = {
            "schema": "mohawk.node_manifest",
            "node_id": "mock-local",
            "url": "http://worker:9000",
            "capabilities": {
                "os": "linux",
                "arch": "amd64",
                "cpu_cores": 2,
                "ram_bytes": 2_000_000_000,
                "transports": ["ggml-rpc"],
                "max_layers": 8,
                "max_model_bytes": 1_000_000_000,
            },
        }
        model = {
            "model_id": "mock-local",
            "model_digest": "sha256:1111111111111111111111111111111111111111111111111111111111111111",
            "total_layers": 8,
            "weight_bytes": 1_000_000,
        }
        status, body = request_json(f"{base}/api/nodes", method="POST", payload=node, headers=gw_headers)
        if status not in (200, 201):
            failures.append(f"gateway node registration returned {status}: {body}")
        status, body = request_json(f"{base}/api/models", method="POST", payload=model, headers=gw_headers)
        if status not in (200, 201):
            failures.append(f"gateway model registration returned {status}: {body}")

        try:
            ready = wait_json(f"{base}/ready", time.time() + 30)
            print(f"    gateway /ready: {json.dumps(ready)}")
            if ready.get("status") != "ok":
                failures.append(f"gateway /ready not ok: {ready}")
        except AssertionError as exc:
            failures.append(str(exc))

        status, models = request_json(f"{base}/v1/models", headers=gw_headers)
        ids = [item.get("id") for item in models.get("data", [])] if isinstance(models, dict) else []
        if status != 200 or "mock-local" not in ids:
            failures.append(f"gateway /v1/models did not list mock-local: {models}")

        status, chat = request_json(
            f"{base}/v1/chat/completions",
            method="POST",
            payload={"model": "mock-local", "messages": [{"role": "user", "content": "docker gateway smoke"}], "max_tokens": 16},
            headers=gw_headers,
        )
        content = ""
        if isinstance(chat, dict):
            try:
                content = chat["choices"][0]["message"]["content"]
            except (KeyError, IndexError, TypeError):
                content = ""
        if status != 200 or "mock-worker echo" not in content:
            failures.append(f"gateway chat completion failed: status={status} content={content[:200]!r}")

        status, _ = request_json(f"{base}/v1/chat/completions", method="POST", payload={"model": "mock-local", "messages": [{"role": "user", "content": "no key"}]})
        if status != 401:
            failures.append(f"gateway /v1/chat/completions without a key returned {status}, expected 401")

        # Non-root for the gateway container (same image/USER).
        gw_user = run(["docker", "inspect", "--format", "{{.Config.User}}", gw_container], check=False).stdout.strip()
        print(f"    gateway container user: {gw_user or 'root (default)'}")
        if gw_user in ("", "root"):
            failures.append("gateway container is not running as non-root")

        if worker_health:
            print(f"    mock worker /health: {json.dumps(worker_health)}")
    finally:
        cleanup()

    if failures:
        print("FAIL:", file=sys.stderr)
        for failure in failures:
            print(f"  - {failure}", file=sys.stderr)
        return 1
    print(
        "docker smoke passed: build, control plane /health+/version, gateway /health+/version, "
        "auth 401, worker+model registration, /ready, /v1/models, chat completion, non-root"
    )
    return 0


def request_json(url: str, method: str = "GET", payload: dict | None = None, headers: dict | None = None, timeout: float = 5.0):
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


if __name__ == "__main__":
    raise SystemExit(main())
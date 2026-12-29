#!/usr/bin/env python3
"""Live proxy gate for the operator dashboard.

Builds the real control plane, Gateway and federationd, starts the mock worker,
registers a node/model, and serves the static dashboard through
gui/mock_server.py --upstream <gateway> (the documented "static UI + proxy"
mode). Then asserts the live HTTP matrix:

  GET /api/jobs                      -> 200 audit-derived completed jobs
                                       (source=audit, completed_only, real
                                       request_ids cross-checked against /api/audit)
  GET /api/federation/rounds/latest  -> 200 enabled/available with either the
                                       coordinator's round or an explicit
                                       "round": null + reason (v1.0
                                       federationd exposes no round listing)
  GET /api/federation/status         -> 200 enabled/available with NO round
                                       in the status envelope

Runs in two security modes:
  trusted (no GATEWAY_ADMIN_KEY): /api/nodes and /api/audit accept the API key
  strict  (GATEWAY_ADMIN_KEY set): operator endpoints require X-Admin-Key, so
       the GUI's jobs/audit panel must show the documented X-Admin-Key 401 note

Finally runs gui/test_client_fallback.js against the live proxy, which executes
the real gui/js/api.js + gui/js/app.js in a DOM stub and asserts the jobs route
(200 rows, or the 401 strict-mode note) and the FL round (or the defined
no-round state) render instead of fabricating job/round data.

Exit 0 only if every assertion passes. No model weights, no real inference: the
worker is the deterministic mock stub. This is a live-proxy check, not a
production WAN/full-model FL/tensor-split/KMS/HSM/native-arm64 claim.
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
import urllib.error
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
NODE_HARNESS = Path(__file__).resolve().parent / "test_client_fallback.js"


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def request(url: str, method: str = "GET", payload: dict | None = None,
           headers: dict | None = None, timeout: float = 10.0):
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


def wait_for(url: str, deadline: float, headers: dict | None = None) -> tuple[int, object]:
    last = None
    while time.time() < deadline:
        try:
            last = request(url, headers=headers or {}, timeout=1.0)
            if last[0] < 500:
                return last
        except Exception as exc:  # noqa: BLE001
            last = exc
        time.sleep(0.1)
    raise SystemExit(f"timeout waiting for {url} (last: {last})")


class Stack:
    def __init__(self) -> None:
        self.procs: list[tuple[str, subprocess.Popen, Path]] = []
        self.tmp = Path(tempfile.mkdtemp(prefix="mf-gui-live-"))

    def start(self, name: str, cmd: list[str], env: dict | None = None) -> subprocess.Popen:
        log = self.tmp / f"{name}.log"
        merged = os.environ.copy()
        if env:
            merged.update({k: str(v) for k, v in env.items()})
        handle = open(log, "w")
        proc = subprocess.Popen(cmd, stdout=handle, stderr=subprocess.STDOUT, text=True, env=merged)
        self.procs.append((name, proc, log))
        return proc

    def stop_all(self) -> None:
        for _, proc, _ in reversed(self.procs):
            proc.terminate()
        for _, proc, _ in self.procs:
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
        shutil.rmtree(self.tmp, ignore_errors=True)


class Checker:
    def __init__(self) -> None:
        self.failures: list[str] = []
        self.passes = 0
        self.mode = ""

    def check(self, name: str, condition: bool, detail: str = "") -> None:
        if self.mode:
            name = f"{self.mode}: {name}"
        if condition:
            self.passes += 1
            print(f"PASS  {name}")
        else:
            self.failures.append(name)
            print(f"FAIL  {name}  {detail}")

    def summary(self, label: str) -> bool:
        print(f"\n--- {label}: {self.passes} passed, {len(self.failures)} failed ---")
        return not self.failures


def build(stack: Stack) -> bool:
    cp_bin = stack.tmp / "mohawk-control-plane"
    gw_bin = stack.tmp / "mohawk-gateway"
    fed_bin = stack.tmp / "federationd"
    ok = True
    for name, cmd in (
        ("control-plane", ["go", "build", "-o", str(cp_bin), "."]),
        ("gateway", ["go", "build", "-o", str(gw_bin), "./cmd/gateway"]),
        ("federationd", ["go", "build", "-o", str(fed_bin), "./cmd/federationd"]),
    ):
        proc = subprocess.run(cmd, cwd=REPO / "control-plane", capture_output=True, text=True)
        if proc.returncode != 0:
            print(f"FAIL  build {name}\n{proc.stderr[-2000:]}")
            ok = False
        else:
            print(f"PASS  build {name}")
    return ok


def register(stack: Stack, base: str, api_key: str, admin_key: str | None, worker_port: int) -> None:
    headers = {"X-API-Key": api_key}
    if admin_key:
        headers["X-Admin-Key"] = admin_key
    status, _ = request(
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
    if status not in (200, 201):
        raise SystemExit(f"register node failed: {status}")
    status, _ = request(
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
    if status not in (200, 201):
        raise SystemExit(f"register model failed: {status}")


def chat(stack: Stack, base: str, api_key: str) -> None:
    status, body = request(
        f"{base}/v1/chat/completions",
        method="POST",
        payload={"model": "mock-local", "messages": [{"role": "user", "content": "live probe"}], "max_tokens": 8},
        headers={"X-API-Key": api_key},
    )
    if status != 200:
        raise SystemExit(f"chat completion failed: {status} {body}")


def start_gui_proxy(stack: Stack, gateway_base: str, api_key: str) -> str:
    port = free_port()
    log = stack.tmp / "gui-proxy.log"
    handle = open(log, "w")
    proc = subprocess.Popen(
        [sys.executable, str(REPO / "gui" / "mock_server.py"),
         "--host", "127.0.0.1", "--port", str(port), "--api-key", api_key,
         "--upstream", gateway_base, "--quiet"],
        stdout=handle, stderr=subprocess.STDOUT, text=True,
    )
    stack.procs.append(("gui-proxy", proc, log))
    base = f"http://127.0.0.1:{port}"
    wait_for(base + "/health", time.time() + 10)
    return base


def run_matrix(chk: Checker, gui_base: str, gateway_base: str, api_key: str,
               admin_key: str | None, strict: bool) -> None:
    mode = "strict" if strict else "trusted"
    chk.mode = mode
    key_headers = {"X-API-Key": api_key}
    admin_headers = {**key_headers, "X-Admin-Key": admin_key or ""}

    def get(path: str, headers: dict | None = None):
        return request(f"{gui_base}{path}", headers=headers or {})

    status, health = get("/health")
    chk.check("/health through GUI proxy 200", status == 200, str(status))
    chk.check("/health is live (no mock=true spoof)",
              isinstance(health, dict) and health.get("mock") is not True,
              json.dumps(health)[:200])
    chk.check("/health version is the real gateway version",
              isinstance(health, dict) and health.get("version") == "1.0.2",
              str(health.get("version")))

    status, nodes = get("/api/nodes", key_headers)
    if not strict:
        chk.check("/api/nodes 200 through proxy", status == 200, str(status))
        chk.check("/api/nodes returns the real registered node",
                  isinstance(nodes, dict) and any(n.get("node_id") == "mock-local" for n in nodes.get("nodes", [])),
                  json.dumps(nodes)[:200])
    else:
        chk.check("/api/nodes with API key only is 401 in strict mode", status == 401, str(status))

    status, _ = get("/api/nodes")
    chk.check("/api/nodes without key 401 (auth passthrough)", status == 401, str(status))

    if not strict:
        status, bearer = get("/api/nodes", {**key_headers, "Authorization": f"Bearer {api_key}"})
        chk.check("/api/nodes 200 with Authorization: Bearer", status == 200, str(status))
        chk.check("Bearer body equals X-API-Key body",
                  isinstance(bearer, dict) and isinstance(nodes, dict)
                  and [n.get("node_id") for n in bearer.get("nodes", [])]
                  == [n.get("node_id") for n in nodes.get("nodes", [])], "")

    # /api/jobs is operator data: in strict mode the API key alone gets 401, so
    # shape-check it with the admin key there (and assert the 401 below).
    jobs_headers = admin_headers if strict else key_headers
    status, jobs = get("/api/jobs", jobs_headers)
    chk.check("GET /api/jobs 200 with a jobs array (route implemented, no 404)",
              status == 200 and isinstance(jobs, dict) and isinstance(jobs.get("jobs"), list),
              f"{status} {json.dumps(jobs)[:200]}")
    chk.check("/api/jobs source=audit completed_only (no job queue claimed)",
              isinstance(jobs, dict) and jobs.get("source") == "audit"
              and jobs.get("completed_only") is True,
              json.dumps(jobs)[:200])
    chk.check("/api/jobs count matches jobs length",
              isinstance(jobs, dict) and jobs.get("count") == len(jobs.get("jobs", [])),
              json.dumps(jobs)[:200])
    chk.check("/api/jobs entries have job_id/model_id/node_id/status",
              isinstance(jobs, dict) and len(jobs.get("jobs", [])) > 0
              and all({"job_id", "model_id", "node_id", "status"} <= set(job)
                      for job in jobs["jobs"]),
              json.dumps(jobs)[:300])
    chk.check("/api/jobs tokens_per_second is null (not measured)",
              isinstance(jobs, dict)
              and all(job.get("tokens_per_second") is None for job in jobs.get("jobs", [])),
              json.dumps(jobs)[:300])
    if not strict:
        status, jobs_bearer = get("/api/jobs",
                                 {**key_headers, "Authorization": f"Bearer {api_key}"})
        chk.check("/api/jobs 200 with Authorization: Bearer and the same job ids as X-API-Key",
                  status == 200 and isinstance(jobs_bearer, dict)
                  and [job.get("job_id") for job in jobs_bearer.get("jobs", [])]
                  == [job.get("job_id") for job in jobs.get("jobs", [])],
                  f"{status} {json.dumps(jobs_bearer)[:200]}")

    status, rnd = get("/api/federation/rounds/latest", key_headers)
    chk.check("GET /api/federation/rounds/latest 200 (defined no-round, not 404)",
              status == 200 and isinstance(rnd, dict),
              f"{status} {json.dumps(rnd)[:200]}")
    chk.check("/api/federation/rounds/latest enabled/available with round or explicit reason",
              isinstance(rnd, dict) and rnd.get("enabled") is True
              and rnd.get("state") == "available"
              and (rnd.get("round") is not None
                   or "no round listing" in rnd.get("reason", "")),
              json.dumps(rnd)[:300])

    status, fed = get("/api/federation/status", key_headers)
    chk.check("live: /api/federation/status 200 enabled/available",
              status == 200 and isinstance(fed, dict) and fed.get("enabled") is True,
              f"{status} {json.dumps(fed)[:200]}")
    has_round = isinstance(fed, dict) and any(
        k in fed for k in ("round", "current_round", "latest_round", "rounds")
    ) or (isinstance(fed, dict) and isinstance(fed.get("coordinator_status"), dict)
          and any(k in fed["coordinator_status"] for k in ("round", "rounds")))
    chk.check("federation status has no round object (fallback path)",
              not has_round, json.dumps(fed)[:300])

    status, audit = get("/api/audit?limit=2", key_headers)
    if not strict:
        # Trusted mode: /api/jobs is served from this same audit ring, so
        # cross-check its ids against real chat-completion audit entries.
        chk.check("/api/audit 200 with entries (audit source for /api/jobs)",
                  status == 200 and isinstance(audit, dict) and len(audit.get("entries", [])) >= 1,
                  f"{status} {json.dumps(audit)[:200]}")
        entries = audit.get("entries", []) if isinstance(audit, dict) else []
        chk.check("/api/audit entries carry request_id",
                  len(entries) >= 1 and all("request_id" in e for e in entries),
                  json.dumps(audit)[:200])

        status, audit_all = get("/api/audit?limit=50", key_headers)
        chk.check("/api/audit?limit=50 200 for the /api/jobs cross-check",
                  status == 200 and isinstance(audit_all, dict), f"{status}")
        all_entries = audit_all.get("entries", []) if isinstance(audit_all, dict) else []
        chat_entries = [
            entry for entry in all_entries
            if entry.get("method") == "POST" and entry.get("path") == "/v1/chat/completions"
        ]
        chat_ids = {entry.get("request_id") for entry in chat_entries}
        job_ids = [job.get("job_id") for job in jobs.get("jobs", [])]
        chk.check("/api/jobs ids are real chat-completion audit entries (no non-chat rows)",
                  bool(job_ids) and all(job_id in chat_ids for job_id in job_ids),
                  f"{len(job_ids)} jobs vs {len(chat_ids)} chat entries")
        chk.check("/api/jobs rows carry status/http_status/worker_outcome",
                  bool(job_ids)
                  and all({"status", "http_status", "worker_outcome"} <= set(job)
                          for job in jobs["jobs"]),
                  json.dumps(jobs["jobs"][:2]))
        first_job = jobs["jobs"][0].get("job_id") if jobs.get("jobs") else None
        newest_chat = chat_entries[-1].get("request_id") if chat_entries else None
        chk.check("/api/jobs newest row is the newest chat completion",
                  first_job is not None and first_job == newest_chat,
                  f"first job={first_job!r} newest chat={newest_chat!r}")
    # Strict mode: /api/audit must be 401 admin_unauthorized; asserted below.

    status, plugin = get("/api/plugin/status", key_headers)
    chk.check("/api/plugin/status 200 optional",
              status == 200 and isinstance(plugin, dict) and plugin.get("required") is False,
              f"{status} {json.dumps(plugin)[:200]}")

    status, _ = get("/api/does-not-exist", key_headers)
    chk.check("unknown /api route 404 through proxy", status == 404, str(status))

    if strict:
        status, body = get("/api/nodes", key_headers)
        chk.check("/api/nodes with API key only 401 admin_unauthorized",
                  status == 401 and isinstance(body, dict)
                  and body.get("error", {}).get("code") == "admin_unauthorized",
                  f"{status} {json.dumps(body)[:200]}")
        status, body = get("/api/audit?limit=2", key_headers)
        chk.check("/api/audit with API key only 401 admin_unauthorized",
                  status == 401 and isinstance(body, dict)
                  and body.get("error", {}).get("code") == "admin_unauthorized",
                  f"{status} {json.dumps(body)[:200]}")
        status, body = get("/api/nodes", admin_headers)
        chk.check("/api/nodes with API key + X-Admin-Key 200",
                  status == 200, str(status))
        status, fed = get("/api/federation/status", key_headers)
        chk.check("/api/federation/status still 200 with API key",
                  status == 200 and isinstance(fed, dict) and fed.get("enabled") is True,
                  f"{status} {json.dumps(fed)[:200]}")
        status, body = get("/api/jobs", key_headers)
        chk.check("/api/jobs with API key only is 401 admin_unauthorized (strict)",
                  status == 401 and isinstance(body, dict)
                  and body.get("error", {}).get("code") == "admin_unauthorized",
                  f"{status} {json.dumps(body)[:200]}")
        status, body = get("/api/jobs", admin_headers)
        chk.check("/api/jobs with API key + X-Admin-Key is 200 (strict)",
                  status == 200 and isinstance(body, dict)
                  and isinstance(body.get("jobs"), list),
                  f"{status} {json.dumps(body)[:200]}")
        status, body = get("/api/federation/rounds/latest", key_headers)
        chk.check("/api/federation/rounds/latest is 200 with API key only (strict)",
                  status == 200 and isinstance(body, dict),
                  f"{status} {json.dumps(body)[:200]}")


def run_node_harness(chk: Checker, gui_base: str, api_key: str, label: str) -> None:
    proc = subprocess.run(
        ["node", str(NODE_HARNESS), "--base", gui_base, "--key", api_key],
        capture_output=True, text=True, cwd=REPO,
    )
    print(proc.stdout.rstrip())
    if proc.stderr.strip():
        print("stderr:", proc.stderr.strip()[:2000])
    chk.check(f"node harness passes ({label})", proc.returncode == 0,
              f"exit {proc.returncode}: {proc.stderr.strip()[:500]}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--skip-build", action="store_true", help="reuse built binaries from --bin-dir")
    parser.add_argument("--bin-dir", default=None, help="directory with mohawk-control-plane/mohawk-gateway/federationd")
    args = parser.parse_args()

    chk = Checker()
    stack = Stack()
    try:
        if args.skip_build and args.bin_dir:
            bins = Path(args.bin_dir)
            for name in ("mohawk-control-plane", "mohawk-gateway", "federationd"):
                if not (bins / name).exists():
                    print(f"FAIL  missing binary {bins / name}")
                    return 1
        else:
            if not build(stack):
                return 1

        api_key = secrets.token_urlsafe(24)
        admin_key = secrets.token_urlsafe(24)
        worker_port = free_port()
        fed_port = free_port()
        fed_base = f"http://127.0.0.1:{fed_port}"

        stack.start("mock-worker", [sys.executable, str(REPO / "deploy" / "mock-worker" / "main.py"),
                                   "--host", "127.0.0.1", "--port", str(worker_port)])
        stack.start("federationd", [str(stack.tmp / "federationd")], {"FL_ADDR": f"127.0.0.1:{fed_port}"})
        wait_for(fed_base + "/v1/federation/status", time.time() + 10)

        cp_port = free_port()
        gw_port = free_port()
        cp_base = f"http://127.0.0.1:{cp_port}"
        gw_base = f"http://127.0.0.1:{gw_port}"

        stack.start("control-plane", [str(stack.tmp / "mohawk-control-plane")],
                   {"CONTROL_PLANE_ADDR": f"127.0.0.1:{cp_port}",
                    "FEDERATIOND_ADDR": fed_base})
        stack.start("gateway", [str(stack.tmp / "mohawk-gateway")],
                   {"GATEWAY_ADDR": f"127.0.0.1:{gw_port}",
                    "GATEWAY_API_KEYS": api_key,
                    "GATEWAY_CONTROL_PLANE_URL": cp_base,
                    "GATEWAY_AUDIT_LOG": str(stack.tmp / "audit-trusted.jsonl")})
        wait_for(cp_base + "/health", time.time() + 20)
        wait_for(gw_base + "/health", time.time() + 20)
        wait_for(fed_base + "/v1/federation/status", time.time() + 20)

        print("\n== trusted mode (no GATEWAY_ADMIN_KEY) ==")
        register(stack, gw_base, api_key, None, worker_port)
        wait_for(gw_base + "/ready", time.time() + 20)
        chat(stack, gw_base, api_key)
        gui_trusted = start_gui_proxy(stack, gw_base, api_key)
        run_matrix(chk, gui_trusted, gw_base, api_key, None, strict=False)
        run_node_harness(chk, gui_trusted, api_key, "trusted")

        print("\n== strict mode (GATEWAY_ADMIN_KEY set) ==")
        # New gateway process: in-memory registry restarts, admin key now required.
        for name, proc, _ in list(stack.procs):
            if name == "gateway":
                proc.terminate()
                proc.wait(timeout=5)
        stack.procs = [(n, p, l) for (n, p, l) in stack.procs if n != "gateway"]
        stack.start("gateway-strict", [str(stack.tmp / "mohawk-gateway")],
                   {"GATEWAY_ADDR": f"127.0.0.1:{gw_port}",
                    "GATEWAY_API_KEYS": api_key,
                    "GATEWAY_ADMIN_KEY": admin_key,
                    "GATEWAY_CONTROL_PLANE_URL": cp_base,
                    "GATEWAY_AUDIT_LOG": str(stack.tmp / "audit-strict.jsonl")})
        wait_for(gw_base + "/health", time.time() + 20)
        register(stack, gw_base, api_key, admin_key, worker_port)
        wait_for(gw_base + "/ready", time.time() + 20)
        chat(stack, gw_base, api_key)
        gui_strict = start_gui_proxy(stack, gw_base, api_key)
        run_matrix(chk, gui_strict, gw_base, api_key, admin_key, strict=True)
        run_node_harness(chk, gui_strict, api_key, "strict")

        ok = chk.summary("LIVE GUI PROXY GATE")
        if not ok:
            print("\nFailures:")
            for name in chk.failures:
                print(f"  - {name}")
        return 0 if ok else 1
    finally:
        stack.stop_all()


if __name__ == "__main__":
    sys.exit(main())
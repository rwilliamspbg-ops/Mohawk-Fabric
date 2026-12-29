#!/usr/bin/env python3
"""Real-inference microbenchmark: Gateway vs direct OpenAI-compatible upstream.

Compares the real Gateway path (control plane + bridge worker + upstream) with
the upstream's own OpenAI-compatible /v1/chat/completions endpoint, using the
same model, prompt, max_tokens, and stream setting. The upstream defaults to a
local Ollama server; any OpenAI-compatible server (e.g. llama.cpp) works.

Design:
  * warm-up requests are discarded and both paths are warmed before timing.
  * paired/interleaved non-streaming measurements alternate paths each repeat
    and alternate the within-repeat order (G,D vs D,G) to limit drift.
  * a concurrency sweep (default 1 and 8) measures each path separately; it is
    not paired, and the JSON says so.
  * streaming TTFT is measured separately for both paths: time from request
    send to the first non-empty content delta, plus total time.
  * if the proxied Gateway path is faster than direct, or the harness is
    confounded (missing warm-up, model mismatch, unverified bridge worker,
    errors, insufficient samples), the run is marked INCONCLUSIVE. This tool
    never claims a product result or a winner.

Exit codes: 0 completed (COMPARED or INCONCLUSIVE; the JSON "status"
  carries the verdict), 2 setup/preflight failure (build/start failure, bad
  arguments). INCONCLUSIVE is a valid result, not a harness crash.

Examples:
  python3 scripts/bench_real.py --start-stack \
      --direct-url http://127.0.0.1:11434 --model qwen2.5-coder:3b
  python3 scripts/bench_real.py --gateway-url http://127.0.0.1:8000 \
      --direct-url http://127.0.0.1:11434 --worker-url http://127.0.0.1:9100
"""

from __future__ import annotations

import argparse
import http.client
import json
import os
import platform
import secrets
import socket
import statistics
import subprocess
import sys
import threading
import time
import traceback
from pathlib import Path
from urllib import error as urlerror
from urllib import request as urlrequest
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUT = ROOT / "build" / "bench" / "real.json"
PROMPT = "List the first 15 even numbers, one per line."
MODEL_ID = "qwen2.5-coder:3b"


def free_port() -> int:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def http_json(
    method: str,
    url: str,
    payload: dict | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = 30.0,
) -> tuple[int, object, dict[str, str]]:
    data = None if payload is None else json.dumps(payload).encode()
    hdrs = dict(headers or {})
    if data is not None:
        hdrs["Content-Type"] = "application/json"
    req = urlrequest.Request(url, data=data, headers=hdrs, method=method)
    try:
        with urlrequest.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", "replace")
            return resp.status, (json.loads(raw) if raw else None), dict(resp.headers)
    except urlerror.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace")
        try:
            body = json.loads(raw) if raw else None
        except json.JSONDecodeError:
            body = raw
        return exc.code, body, dict(exc.headers)
    except (urlerror.URLError, TimeoutError, ConnectionError) as exc:
        return 0, {"error": {"message": str(exc), "type": "transport_error"}}, {}


def pct(sorted_values: list[float], p: float) -> float:
    if not sorted_values:
        return 0.0
    if len(sorted_values) == 1:
        return round(sorted_values[0], 3)
    idx = min(len(sorted_values) - 1, max(0, int(round((len(sorted_values) - 1) * p / 100.0))))
    return round(sorted_values[idx], 3)


def pct_change(new: float | None, old: float | None) -> float | None:
    if new is None or old in (None, 0):
        return None
    return round((new - old) / old * 100.0, 2)


def summarize(results: list[dict], elapsed_s: float, expected: int) -> dict:
    ok = [r for r in results if r.get("ok")]
    lats = sorted(r["latency_ms"] for r in ok)
    return {
        "requests": len(results),
        "expected": expected,
        "completed": len(ok),
        "errors": len(results) - len(ok),
        "latency_ms": {
            "p50": pct(lats, 50),
            "p95": pct(lats, 95),
            "min": round(min(lats), 3) if lats else None,
            "max": round(max(lats), 3) if lats else None,
            "mean": round(statistics.fmean(lats), 3) if lats else None,
        },
        "throughput_rps": round(len(ok) / elapsed_s, 3) if elapsed_s > 0 else None,
        "error_samples": [r for r in results if not r.get("ok")][:5],
    }


def chat_once(
    base_url: str,
    api_key: str | None,
    model: str,
    max_tokens: int,
    timeout: float = 300.0,
) -> dict:
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": PROMPT}],
        "max_tokens": max_tokens,
        "stream": False,
    }
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if api_key:
        headers["X-API-Key"] = api_key
    started = time.perf_counter()
    status, body, _ = http_json("POST", base_url + "/v1/chat/completions", payload, headers, timeout)
    elapsed_ms = (time.perf_counter() - started) * 1000.0
    ok = status == 200 and isinstance(body, dict) and bool(body.get("choices"))
    content = ""
    tokens = None
    if ok:
        choice = body["choices"][0] if body["choices"] else {}
        message = choice.get("message") or {}
        content = message.get("content") or ""
        usage = body.get("usage") or {}
        tokens = usage.get("completion_tokens")
        if tokens is None:
            tokens = len(content.split())
    return {
        "status": status,
        "ok": ok,
        "latency_ms": round(elapsed_ms, 3),
        "output_tokens": tokens if ok else None,
        "content_chars": len(content) if ok else None,
        "error": None if ok else str(body)[:300],
    }


def stream_once(
    base_url: str,
    api_key: str | None,
    model: str,
    max_tokens: int,
    timeout: float = 300.0,
) -> dict:
    parsed = urlparse(base_url)
    conn = http.client.HTTPConnection(parsed.hostname, parsed.port or 80, timeout=timeout)
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": PROMPT}],
        "max_tokens": max_tokens,
        "stream": True,
    }
    headers = {"Content-Type": "application/json", "Accept": "text/event-stream"}
    if api_key:
        headers["X-API-Key"] = api_key
    started = time.perf_counter()
    ttft: float | None = None
    content = ""
    chunks = 0
    status = 0
    error: str | None = None
    try:
        conn.request(
            "POST",
            "/v1/chat/completions",
            body=json.dumps(payload).encode(),
            headers=headers,
        )
        response = conn.getresponse()
        status = response.status
        buffer = b""
        while True:
            chunk = response.read(4096)
            if not chunk:
                break
            buffer += chunk
            while b"\n\n" in buffer:
                block, buffer = buffer.split(b"\n\n", 1)
                for line in block.decode("utf-8", "replace").splitlines():
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        continue
                    try:
                        obj = json.loads(data)
                    except json.JSONDecodeError:
                        continue
                    choices = obj.get("choices") or []
                    if not choices:
                        continue
                    delta = choices[0].get("delta") or {}
                    text = delta.get("content") or ""
                    if text:
                        if ttft is None:
                            ttft = (time.perf_counter() - started) * 1000.0
                        content += text
                        chunks += 1
    except (OSError, http.client.HTTPException) as exc:
        error = str(exc)
    finally:
        conn.close()
    total_ms = (time.perf_counter() - started) * 1000.0
    ok = status == 200 and bool(content)
    return {
        "status": status,
        "ok": ok,
        "latency_ms": round(total_ms, 3),
        "ttft_ms": round(ttft, 3) if ttft is not None else None,
        "chunks": chunks,
        "output_tokens_approx": len(content.split()) if content else 0,
        "error": error or (None if ok else "empty stream or non-200 status"),
    }


def burst(
    base_url: str,
    api_key: str | None,
    model: str,
    count: int,
    concurrency: int,
    max_tokens: int,
    stream: bool,
) -> tuple[list[dict], float]:
    results: list[dict] = []
    lock = threading.Lock()
    barrier = threading.Barrier(count) if concurrency > 1 else None

    def run(_index: int) -> None:
        if barrier is not None:
            barrier.wait(timeout=30.0)
        result = (
            stream_once(base_url, api_key, model, max_tokens)
            if stream
            else chat_once(base_url, api_key, model, max_tokens)
        )
        with lock:
            results.append(result)

    started = time.perf_counter()
    if concurrency <= 1:
        for index in range(count):
            run(index)
    else:
        threads = [
            threading.Thread(target=run, args=(index,), daemon=True)
            for index in range(count)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
    return results, time.perf_counter() - started


class Stack:
    def __init__(
        self,
        run_dir: Path,
        model: str,
        upstream: str,
        layers: int,
        bytes_: int,
        api_key: str | None = None,
        admin_key: str | None = None,
    ) -> None:
        self.run_dir = run_dir
        self.model = model
        self.upstream = upstream
        self.layers = layers
        self.bytes_ = bytes_
        self.cp_port = free_port()
        self.worker_port = free_port()
        self.gw_port = free_port()
        self.api_key = api_key or secrets.token_urlsafe(24)
        self.admin_key = admin_key or secrets.token_urlsafe(24)
        self.processes: list[subprocess.Popen] = []
        self.logs: dict[str, Path] = {}
        self.worker_url = f"http://127.0.0.1:{self.worker_port}"

    def _build(self) -> None:
        tmp = ROOT / "control-plane" / "tmp"
        tmp.mkdir(parents=True, exist_ok=True)
        for name, target in (("mohawk-control-plane", "."), ("mohawk-gateway", "./cmd/gateway")):
            binary = tmp / name
            if binary.exists():
                binary.unlink()
            proc = subprocess.run(
                ["go", "build", "-o", str(binary), target],
                cwd=ROOT / "control-plane",
                capture_output=True,
                text=True,
            )
            if proc.returncode != 0:
                raise RuntimeError(f"go build {target} failed:\n{proc.stderr}")

    def _popen(self, name: str, argv: list[str], env: dict[str, str]) -> subprocess.Popen:
        log_path = self.run_dir / f"{name}.log"
        self.logs[name] = log_path
        handle = log_path.open("wb")
        proc = subprocess.Popen(argv, env={**os.environ, **env}, stdout=handle, stderr=subprocess.STDOUT)
        proc._mf_log_handle = handle  # type: ignore[attr-defined]
        self.processes.append(proc)
        return proc

    def _wait(self, url: str, name: str, timeout_s: float = 30.0) -> None:
        deadline = time.monotonic() + timeout_s
        last = ""
        while time.monotonic() < deadline:
            status, body, _ = http_json("GET", url, timeout=3.0)
            if status == 200:
                return
            last = f"{status} {body}"
            if any(proc.poll() is not None for proc in self.processes):
                raise RuntimeError(f"{name} exited early; log: {self.logs.get(name)}")
            time.sleep(0.1)
        raise RuntimeError(f"timed out waiting for {url} ({last}); log: {self.logs.get(name)}")

    def start(self) -> None:
        self.run_dir.mkdir(parents=True, exist_ok=True)
        self._build()

        self._popen(
            "control-plane",
            [str(ROOT / "control-plane" / "tmp" / "mohawk-control-plane")],
            {"CONTROL_PLANE_ADDR": f"127.0.0.1:{self.cp_port}"},
        )
        self._wait(f"http://127.0.0.1:{self.cp_port}/health", "control plane")

        self._popen(
            "real-worker",
            [
                sys.executable,
                str(ROOT / "scripts" / "real_worker.py"),
                "--port",
                str(self.worker_port),
                "--upstream",
                self.upstream,
                "--model",
                self.model,
            ],
            {},
        )
        self._wait(f"http://127.0.0.1:{self.worker_port}/health", "real bridge worker")

        nodes = [
            {
                "schema": "mohawk.node_manifest",
                "node_id": "w1",
                "created_at": "2026-12-29T00:00:00Z",
                "url": self.worker_url,
                "capabilities": {
                    "os": "linux",
                    "arch": "amd64",
                    "cpu_cores": 4,
                    "ram_bytes": 8_000_000_000,
                    "transports": ["ggml-rpc"],
                    "max_model_bytes": self.bytes_ + 1,
                    "max_layers": self.layers + 8,
                },
            }
        ]
        models = [
            {
                "model_id": self.model,
                "model_digest": "sha256:real-worker",
                "total_layers": self.layers,
                "weight_bytes": self.bytes_,
            }
        ]
        (self.run_dir / "nodes.json").write_text(json.dumps(nodes, indent=2))
        (self.run_dir / "models.json").write_text(json.dumps(models, indent=2))

        self._popen(
            "gateway",
            [str(ROOT / "control-plane" / "tmp" / "mohawk-gateway")],
            {
                "GATEWAY_ADDR": f"127.0.0.1:{self.gw_port}",
                "GATEWAY_API_KEYS": self.api_key,
                "GATEWAY_ADMIN_KEY": self.admin_key,
                "GATEWAY_NODES_FILE": str(self.run_dir / "nodes.json"),
                "GATEWAY_MODELS_FILE": str(self.run_dir / "models.json"),
                "GATEWAY_AUDIT_LOG": str(self.run_dir / "audit.jsonl"),
                "GATEWAY_CONTROL_PLANE_URL": f"http://127.0.0.1:{self.cp_port}",
                "GATEWAY_HEALTH_INTERVAL_MS": "500",
                "GATEWAY_REQUEST_TIMEOUT_MS": "120000",
            },
        )
        self._wait(f"http://127.0.0.1:{self.gw_port}/ready", "gateway")

    @property
    def gateway_url(self) -> str:
        return f"http://127.0.0.1:{self.gw_port}"

    def stop(self) -> None:
        for proc in reversed(self.processes):
            if proc.poll() is None:
                proc.terminate()
        for proc in self.processes:
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
            handle = getattr(proc, "_mf_log_handle", None)
            if handle is not None:
                try:
                    handle.close()
                except OSError:
                    pass


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--gateway-url", default=None, help="Gateway base URL (omit with --start-stack)")
    parser.add_argument("--direct-url", default="http://127.0.0.1:11434", help="direct OpenAI-compatible upstream")
    parser.add_argument("--model", default=MODEL_ID, help="model name served by both paths")
    parser.add_argument("--api-key", default=None, help="Gateway API key (or set MF_BENCH_API_KEY); required for external Gateway runs")
    parser.add_argument("--admin-key", default=None, help="Gateway admin key (or set MF_BENCH_ADMIN_KEY); required for external Gateway runs")
    parser.add_argument("--worker-url", default=None, help="bridge worker URL behind the Gateway (verification)")
    parser.add_argument("--max-tokens", type=int, default=32)
    parser.add_argument("--repeats", type=int, default=3, help="paired repeats (default 3)")
    parser.add_argument("--requests", type=int, default=3, help="paired requests per path per repeat (default 3)")
    parser.add_argument("--concurrency-levels", type=int, nargs="+", default=[1, 8])
    parser.add_argument("--concurrency-requests", type=int, default=4, help="requests per path per concurrency level")
    parser.add_argument("--stream-repeats", type=int, default=3)
    parser.add_argument("--start-stack", action="store_true", help="build and start CP + real bridge worker + Gateway")
    parser.add_argument("--keep-stack", action="store_true", help="leave the stack running after the run")
    parser.add_argument("--upstream", default=None, help="upstream for --start-stack (default: --direct-url)")
    parser.add_argument("--layers", type=int, default=40, help="declared model layers for --start-stack")
    parser.add_argument("--bytes", type=int, default=2_000_000_000, help="declared model bytes for --start-stack")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    return parser.parse_args(argv)


def main(argv: list[str]) -> int:
    args = parse_args(argv)
    if args.repeats < 2 or args.requests < 3:
        print("ERROR: --repeats must be >= 2 and --requests >= 3 for a paired comparison", file=sys.stderr)
        return 2
    if args.max_tokens < 1:
        print("ERROR: --max-tokens must be >= 1", file=sys.stderr)
        return 2

    if not args.start_stack:
        if not args.api_key:
            args.api_key = os.environ.get("MF_BENCH_API_KEY")
        if not args.admin_key:
            args.admin_key = os.environ.get("MF_BENCH_ADMIN_KEY")
        if not args.api_key:
            print("ERROR: --api-key (or MF_BENCH_API_KEY) is required when using an external Gateway", file=sys.stderr)
            return 2
        if not args.admin_key:
            print("ERROR: --admin-key (or MF_BENCH_ADMIN_KEY) is required when using an external Gateway", file=sys.stderr)
            return 2

    args.out.parent.mkdir(parents=True, exist_ok=True)
    perf_start = time.perf_counter()
    run_dir = ROOT / "build" / "bench" / "runs" / time.strftime("real-%Y%m%dT%H%M%SZ")
    result: dict = {
        "schema": "mohawk.bench.real.v1",
        "claim_level": "microbenchmark",
        "microbenchmark": True,
        "not_product_benchmark": True,
        "status": "ERROR",
        "started_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "non_claims": [
            "not a product benchmark, throughput/latency claim, or SLO; single host/model/config",
            "not tokens/sec or a token-quality claim; prompt and max_tokens are fixed and small",
            "no comparison to other frameworks or hardware unless the same conditions are documented",
            "streaming output-token counts are whitespace splits, not engine-reported tokens, when usage is absent",
            "numbers are not comparable across models, hardware, loads, upstream versions, or Gateway versions",
        ],
        "confounds": [],
    }
    stack: Stack | None = None
    gateway_url = args.gateway_url
    direct_url = args.direct_url.rstrip("/")
    worker_url = args.worker_url

    try:
        if args.start_stack:
            run_dir.mkdir(parents=True, exist_ok=True)
            args.api_key = args.api_key or os.environ.get("MF_BENCH_API_KEY") or secrets.token_urlsafe(24)
            args.admin_key = args.admin_key or os.environ.get("MF_BENCH_ADMIN_KEY") or secrets.token_urlsafe(24)
            stack = Stack(
                run_dir,
                args.model,
                args.upstream or direct_url,
                args.layers,
                args.bytes,
                api_key=args.api_key,
                admin_key=args.admin_key,
            )
            stack.start()
            gateway_url = stack.gateway_url
            worker_url = stack.worker_url

        if not gateway_url:
            raise RuntimeError("--gateway-url is required unless --start-stack is used")
        gateway_url = gateway_url.rstrip("/")

        # Preflight: both endpoints must serve the same model, and the Gateway's
        # worker must be the real bridge worker when its URL is known.
        gw_version_status, gw_version, _ = http_json("GET", gateway_url + "/version", timeout=5.0)
        if gw_version_status != 200:
            raise RuntimeError(f"Gateway /version returned {gw_version_status}: {gw_version}")
        gw_models_status, gw_models, _ = http_json(
            "GET",
            gateway_url + "/v1/models",
            headers={"X-API-Key": args.api_key},
            timeout=10.0,
        )
        if gw_models_status != 200:
            raise RuntimeError(f"Gateway /v1/models returned {gw_models_status}: {gw_models}")
        gw_ids = {
            (m.get("id") or m.get("model"))
            for m in (gw_models.get("data") if isinstance(gw_models, dict) else [])
            if isinstance(m, dict)
        }
        direct_status, direct_models, _ = http_json("GET", direct_url + "/v1/models", timeout=10.0)
        if direct_status != 200:
            raise RuntimeError(f"direct /v1/models returned {direct_status}: {direct_models}")
        direct_ids = set()
        if isinstance(direct_models, dict):
            for item in direct_models.get("data") or direct_models.get("models") or []:
                if isinstance(item, dict):
                    direct_ids.add(item.get("id") or item.get("name"))
        if args.model not in gw_ids:
            raise RuntimeError(f"model {args.model!r} not served by Gateway; served: {sorted(gw_ids)[:10]}")
        if args.model not in direct_ids:
            raise RuntimeError(f"model {args.model!r} not served by direct upstream; served: {sorted(direct_ids)[:10]}")
        if gateway_url == direct_url:
            raise RuntimeError("gateway-url and direct-url are identical; that is not a comparison")

        worker_verified = False
        nodes: list[dict] = []
        if worker_url:
            node_status, nodes_body, _ = http_json(
                "GET",
                gateway_url + "/api/nodes",
                headers={"X-API-Key": args.api_key, "X-Admin-Key": args.admin_key},
                timeout=10.0,
            )
            if node_status == 200 and isinstance(nodes_body, dict):
                nodes = nodes_body.get("nodes") or []
                worker_verified = any(node.get("url") == worker_url for node in nodes if isinstance(node, dict))
            if not worker_verified:
                result["confounds"].append(
                    f"Gateway worker URL {worker_url!r} not found in /api/nodes"
                )
        else:
            result["confounds"].append(
                "Gateway worker URL not provided; cannot verify the Gateway proxies to the real bridge worker"
            )

        # Warm-up: load the model in the upstream and warm the Gateway path.
        warmup_errors = 0
        warmup_samples: list[dict] = []
        for path, base, key in (
            ("direct", direct_url, None),
            ("gateway", gateway_url, args.api_key),
        ):
            for _ in range(5):
                sample = chat_once(base, key, args.model, min(8, args.max_tokens))
                warmup_samples.append({"path": path, **sample})
                if not sample["ok"]:
                    warmup_errors += 1
        if warmup_errors:
            result["confounds"].append(f"{warmup_errors} warm-up request(s) failed")

        # Paired/interleaved non-streaming comparison at concurrency 1.
        pairs: list[dict] = []
        for repeat in range(args.repeats):
            order = ["gateway", "direct"] if repeat % 2 == 0 else ["direct", "gateway"]
            for index in range(args.requests):
                samples: dict[str, dict] = {}
                for path in order:
                    base = gateway_url if path == "gateway" else direct_url
                    key = args.api_key if path == "gateway" else None
                    samples[path] = chat_once(base, key, args.model, args.max_tokens)
                pairs.append(
                    {
                        "repeat": repeat,
                        "index": index,
                        "order": order,
                        "gateway_ms": samples["gateway"]["latency_ms"],
                        "direct_ms": samples["direct"]["latency_ms"],
                        "gateway_ok": samples["gateway"]["ok"],
                        "direct_ok": samples["direct"]["ok"],
                        "delta_ms": round(samples["gateway"]["latency_ms"] - samples["direct"]["latency_ms"], 3),
                    }
                )

        def aggregate(path: str) -> dict:
            # Paired latency-only summary; throughput is not defined for a
            # paired/interleaved sequence, so throughput_rps is null.
            return summarize(
                [
                    {
                        "ok": p["gateway_ok"] if path == "gateway" else p["direct_ok"],
                        "latency_ms": p["gateway_ms"] if path == "gateway" else p["direct_ms"],
                    }
                    for p in pairs
                ],
                0.0,
                len(pairs),
            )

        # Concurrency sweep: each path separately (not paired).
        concurrency_results: dict[str, dict] = {}
        for level in args.concurrency_levels:
            concurrency_results[str(level)] = {}
            for path, base, key in (
                ("gateway", gateway_url, args.api_key),
                ("direct", direct_url, None),
            ):
                for _ in range(2):
                    burst(base, key, args.model, 2, 1, args.max_tokens, stream=False)
                results, elapsed = burst(
                    base, key, args.model, args.concurrency_requests, level, args.max_tokens, stream=False
                )
                entry = summarize(results, elapsed, args.concurrency_requests)
                entry["paired"] = False
                concurrency_results[str(level)][path] = entry

        # Streaming TTFT, interleaved by repeat.
        stream_samples: dict[str, list[dict]] = {"gateway": [], "direct": []}
        for repeat in range(args.stream_repeats):
            order = ["gateway", "direct"] if repeat % 2 == 0 else ["direct", "gateway"]
            for path in order:
                base = gateway_url if path == "gateway" else direct_url
                key = args.api_key if path == "gateway" else None
                stream_samples[path].append(stream_once(base, key, args.model, args.max_tokens))

        def stream_summary(path: str) -> dict:
            values = [r for r in stream_samples[path] if r.get("ok")]
            ttfts = sorted(r["ttft_ms"] for r in values if r.get("ttft_ms") is not None)
            totals = sorted(r["latency_ms"] for r in values)
            return {
                "requests": len(stream_samples[path]),
                "completed": len(values),
                "errors": len(stream_samples[path]) - len(values),
                "ttft_ms": {
                    "p50": pct(ttfts, 50),
                    "p95": pct(ttfts, 95),
                    "min": round(min(ttfts), 3) if ttfts else None,
                    "max": round(max(ttfts), 3) if ttfts else None,
                },
                "total_ms": {
                    "p50": pct(totals, 50),
                    "p95": pct(totals, 95),
                    "min": round(min(totals), 3) if totals else None,
                    "max": round(max(totals), 3) if totals else None,
                },
                "samples": stream_samples[path],
                "chunk_counts": [s.get("chunks") for s in stream_samples[path]],
                "single_chunk": bool([s for s in stream_samples[path] if s.get("ok")])
                and all(s.get("chunks") == 1 for s in stream_samples[path] if s.get("ok")),
            }

        gateway_vals = [p["gateway_ms"] for p in pairs if p["gateway_ok"]]
        direct_vals = [p["direct_ms"] for p in pairs if p["direct_ok"]]
        gateway_p50 = pct(sorted(gateway_vals), 50) if gateway_vals else None
        direct_p50 = pct(sorted(direct_vals), 50) if direct_vals else None
        deltas = [p["delta_ms"] for p in pairs if p["gateway_ok"] and p["direct_ok"]]
        gateway_wins = sum(1 for d in deltas if d < 0)
        direct_wins = sum(1 for d in deltas if d > 0)
        ties = len(deltas) - gateway_wins - direct_wins
        paired_summary = {
            "pairs": len(deltas),
            "median_delta_ms": round(statistics.median(deltas), 3) if deltas else None,
            "mean_delta_ms": round(statistics.fmean(deltas), 3) if deltas else None,
            "gateway_faster": gateway_wins,
            "direct_faster": direct_wins,
            "ties": ties,
        }
        if gateway_p50 is not None and direct_p50:
            pct_delta = round((gateway_p50 - direct_p50) / direct_p50 * 100.0, 2)
        else:
            pct_delta = None

        faster_signals: list[str] = []
        if gateway_p50 is not None and direct_p50 and gateway_p50 < direct_p50 * 0.98:
            faster_signals.append(
                f"aggregate p50 Gateway {gateway_p50:.1f} ms vs direct {direct_p50:.1f} ms "
                f"({pct_change(gateway_p50, direct_p50):+.2f}%)"
            )
        median_delta = paired_summary["median_delta_ms"]
        if median_delta is not None and direct_p50 and median_delta < -max(5.0, 0.02 * direct_p50):
            faster_signals.append(
                f"paired median delta {median_delta:.1f} ms "
                f"({median_delta / direct_p50 * 100:+.2f}% of direct p50)"
            )
        concurrency_1 = concurrency_results.get("1", {})
        g1 = concurrency_1.get("gateway", {}).get("latency_ms", {}).get("p50")
        d1 = concurrency_1.get("direct", {}).get("latency_ms", {}).get("p50")
        if g1 is not None and d1 is not None and g1 < d1 * 0.98:
            faster_signals.append(
                f"concurrency-1 p50 Gateway {g1:.1f} ms vs direct {d1:.1f} ms "
                f"({pct_change(g1, d1):+.2f}%)"
            )

        def stream_single_chunk(path: str) -> bool:
            samples = [s for s in stream_samples[path] if s.get("ok")]
            return bool(samples) and all(s.get("chunks") == 1 for s in samples)

        single_chunk_paths = [path for path in ("gateway", "direct") if stream_single_chunk(path)]
        if single_chunk_paths:
            result["confounds"].append(
                "streaming delivered a single chunk on "
                + " and ".join(single_chunk_paths)
                + "; TTFT equals total and is not a resolvable first-token measurement"
            )

        reasons = list(result["confounds"])
        if warmup_errors:
            reasons.append(f"{warmup_errors} warm-up request(s) failed")
        if not gateway_vals or not direct_vals:
            reasons.append("no successful paired samples on one or both paths")
        if len(deltas) < max(6, args.repeats * args.requests):
            reasons.append("insufficient successful paired samples")
        if faster_signals:
            reasons.append("proxied Gateway path is faster than direct: " + " | ".join(faster_signals))
        if not any(r["ok"] for r in stream_samples["gateway"]) or not any(r["ok"] for r in stream_samples["direct"]):
            reasons.append("streaming TTFT not measured successfully on both paths")
        status = "COMPARED" if not reasons else "INCONCLUSIVE"
        if status == "COMPARED":
            interpretation = (
                f"Gateway p50 {gateway_p50:.1f} ms vs direct p50 {direct_p50:.1f} ms "
                f"({pct_delta:+.2f}%) in this run; Gateway was slower or equal. "
                "Microbenchmark only: not a product result, SLO, or throughput claim."
            )
        else:
            interpretation = "INCONCLUSIVE: " + "; ".join(reasons)

        result.update({
            "status": status,
            "verdict": {
                "interpretation": interpretation,
                "reasons": reasons,
                "gateway_p50_ms": gateway_p50,
                "direct_p50_ms": direct_p50,
                "gateway_vs_direct_p50_pct": pct_delta,
                "paired": paired_summary,
                "faster_signals": faster_signals,
                "gateway_faster_than_direct": bool(faster_signals),
            },
            "request": {
                "model": args.model,
                "prompt": PROMPT,
                "max_tokens": args.max_tokens,
                "stream": False,
                "note": "temperature is omitted: the v1.0 Gateway/bridge supports the documented subset only",
            },
            "paired": {
                "concurrency": 1,
                "gateway": aggregate("gateway"),
                "direct": aggregate("direct"),
                "pairs": pairs,
                "summary": paired_summary,
            },
            "concurrency": concurrency_results,
            "streaming": {
                "gateway": stream_summary("gateway"),
                "direct": stream_summary("direct"),
                "note": "TTFT is time to the first non-empty content delta; output_token counts are whitespace splits when usage is absent",
            },
            "preflight": {
                "gateway_version": gw_version,
                "gateway_model_ids": sorted(gw_ids),
                "direct_model_ids": sorted(direct_ids),
                "worker_url": worker_url,
                "gateway_worker_verified": worker_verified,
                "nodes": nodes,
                "warmup_errors": warmup_errors,
            },
            "stack": {
                "gateway_url": gateway_url,
                "direct_url": direct_url,
                "worker_url": worker_url,
                "started_by_harness": bool(args.start_stack),
                "upstream": args.upstream or direct_url,
                "run_dir": str(run_dir),
            },
            "environment": {
                "host": platform.node(),
                "platform": platform.platform(),
                "python": sys.version.split()[0],
                "cpu_count": os.cpu_count(),
                "gateway_version": (gw_version or {}).get("version") if isinstance(gw_version, dict) else None,
                "version_file": (ROOT / "VERSION").read_text().strip(),
                "repo_head": subprocess.run(
                    ["git", "rev-parse", "--short", "HEAD"],
                    cwd=ROOT,
                    capture_output=True,
                    text=True,
                ).stdout.strip(),
            },
            "notes": (
                "Paired non-streaming samples alternate paths and order per repeat; "
                "the concurrency sweep is per-path, not paired. Streaming TTFT is "
                "separate. The Gateway path includes the control plane, bridge "
                "worker, and upstream; the direct path is the upstream's own "
                "OpenAI API. An INCONCLUSIVE verdict means this run cannot "
                "establish a Gateway-vs-direct difference, not that they are equal."
            ),
        })
    except Exception as exc:  # noqa: BLE001 - report setup failures as JSON/exit 2
        result["status"] = "ERROR"
        result["error"] = f"{type(exc).__name__}: {exc}"
        print(f"ERROR: {result['error']}", file=sys.stderr)
        print(traceback.format_exc(), file=sys.stderr)
        code = 2
    else:
        code = 0
        print(
            json.dumps(
                {
                    "status": result["status"],
                    "gateway_p50_ms": result["verdict"]["gateway_p50_ms"],
                    "direct_p50_ms": result["verdict"]["direct_p50_ms"],
                    "gateway_vs_direct_p50_pct": result["verdict"]["gateway_vs_direct_p50_pct"],
                    "reasons": result["verdict"]["reasons"],
                    "out": str(args.out),
                },
                indent=2,
            )
        )
        if result["status"] != "COMPARED":
            print(f"INCONCLUSIVE: {result['verdict']['interpretation']}", file=sys.stderr)

    result["finished_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    result["duration_s"] = round(time.perf_counter() - perf_start, 3)
    args.out.write_text(json.dumps(result, indent=2) + "\n")
    if stack is not None and not args.keep_stack:
        stack.stop()
    elif stack is not None:
        print(f"stack kept running: Gateway {result.get('stack', {}).get('gateway_url')}", file=sys.stderr)
    return code


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
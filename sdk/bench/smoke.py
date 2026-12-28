#!/usr/bin/env python3
"""Small controlled smoke benchmark for the mock Gateway and contract parser.

This is NOT a product benchmark. It measures loopback latency/throughput of a
deterministic mock Gateway and local JSON parsing on this machine. It does not
measure model quality, real inference, WAN behavior, or production throughput,
and it must not be quoted as such.

Usage:
    python3 sdk/bench/smoke.py --requests 30
    python3 sdk/bench/smoke.py --requests 30 --stream
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import statistics
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
SDK_ROOT = HERE.parent
REPO_ROOT = SDK_ROOT.parent
MOCK = REPO_ROOT / "sdk/mockgateway/mock_gateway.py"


def start_mock() -> tuple[subprocess.Popen, str]:
    process = subprocess.Popen(
        [sys.executable, str(MOCK), "--port", "0", "--api-key", "bench-key"],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    line = process.stdout.readline()
    if not line:
        process.kill()
        raise RuntimeError("mock failed to start")
    return process, json.loads(line)["url"]


def percentiles(values: list[float]) -> dict[str, float]:
    ordered = sorted(values)
    def pick(quantile: float) -> float:
        index = min(len(ordered) - 1, max(0, int(round(quantile * (len(ordered) - 1)))))
        return ordered[index]
    return {
        "p50_ms": round(pick(0.50) * 1000, 3),
        "p95_ms": round(pick(0.95) * 1000, 3),
        "min_ms": round(min(ordered) * 1000, 3),
        "max_ms": round(max(ordered) * 1000, 3),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Mock Gateway micro-benchmark (not a product benchmark)")
    parser.add_argument("--requests", type=int, default=30)
    parser.add_argument("--warmup", type=int, default=5)
    parser.add_argument("--stream", action="store_true", help="use streaming chat requests")
    parser.add_argument("--base-url", default=None, help="use an existing Gateway instead of the mock")
    parser.add_argument("--api-key", default=None)
    parser.add_argument("--json", action="store_true", help="print JSON only")
    args = parser.parse_args()

    process = None
    if args.base_url:
        base_url = args.base_url.rstrip("/")
    else:
        process, base_url = start_mock()
        args.api_key = args.api_key or "bench-key"

    sys.path.insert(0, str(SDK_ROOT / "python"))
    from mohawk_fabric import ChatMessage, Client  # noqa: E402

    client = Client(base_url, api_key=args.api_key, timeout=30.0)
    messages = [ChatMessage("user", "benchmark smoke request")]
    try:
        version = client.version()
        for _ in range(args.warmup):
            if args.stream:
                client.chat_stream_text(messages, max_tokens=32)
            else:
                client.chat_completion(messages, max_tokens=32)

        latencies: list[float] = []
        started = time.perf_counter()
        for _ in range(args.requests):
            begin = time.perf_counter()
            if args.stream:
                client.chat_stream_text(messages, max_tokens=32)
            else:
                client.chat_completion(messages, max_tokens=32)
            latencies.append(time.perf_counter() - begin)
        elapsed = time.perf_counter() - started

        # Deterministic parse throughput: parse every example repeatedly.
        examples = sorted((REPO_ROOT / "bridge/examples").glob("*.json"))
        payloads = [path.read_bytes() for path in examples]
        parse_iterations = max(1, args.requests * 20)
        parse_start = time.perf_counter()
        for _ in range(parse_iterations):
            for payload in payloads:
                import json as json_module
                json_module.loads(payload)
        parse_elapsed = time.perf_counter() - parse_start
    finally:
        if process is not None:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()

    report = {
        "benchmark": "mock-gateway-loopback-smoke",
        "claim_level": "microbenchmark",
        "not_product_benchmark": True,
        "environment": {
            "platform": platform.platform(),
            "python": sys.version.split()[0],
            "requests": args.requests,
            "stream": args.stream,
            "mock_or_gateway": "mock" if not args.base_url else args.base_url,
            "gateway_version": version.get("version") if isinstance(version, dict) else None,
            "contract_version": version.get("contract_version") if isinstance(version, dict) else None,
        },
        "chat": {
            "requests": args.requests,
            "ops_per_s": round(args.requests / elapsed, 2) if elapsed > 0 else None,
            **percentiles(latencies),
        },
        "contract_parse": {
            "examples": len(payloads),
            "iterations": parse_iterations,
            "ops_per_s": round((len(payloads) * parse_iterations) / parse_elapsed, 1) if parse_elapsed > 0 else None,
        },
        "disclaimer": (
            "Loopback mock Gateway and in-process JSON parsing only. No model inference, "
            "no WAN, no production throughput or latency claim."
        ),
    }
    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        print("Mohawk Fabric smoke benchmark (mock loopback, NOT a product benchmark)")
        print(f"  requests: {args.requests} ({'stream' if args.stream else 'non-stream'}), warmup {args.warmup}")
        chat = report["chat"]
        print(f"  chat: {chat['ops_per_s']} ops/s, p50 {chat['p50_ms']} ms, p95 {chat['p95_ms']} ms, "
              f"min {chat['min_ms']} ms, max {chat['max_ms']} ms")
        parse = report["contract_parse"]
        print(f"  example JSON parse: {parse['ops_per_s']} ops/s over {parse['iterations']} iterations")
        print("  disclaimer: mock loopback only; no model inference or production claim.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

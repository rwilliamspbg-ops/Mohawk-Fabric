#!/usr/bin/env python3
"""Real inference bridge worker for Mohawk Fabric's Gateway.

The Gateway speaks the internal bridge contract (``mohawk.inference_job`` on
``POST /v1/inference``) and returns OpenAI-shaped completions. This adapter
translates that contract to an OpenAI-compatible inference upstream
(default: Ollama at http://127.0.0.1:11434, or any llama.cpp server exposing
``/v1/chat/completions``). It performs no inference itself; it is a thin,
explicit translator so a real model can be exercised through the real Gateway.

Start it with, for example::

    python3 scripts/real_worker.py --port 9100 \
        --upstream http://127.0.0.1:11434 \
        --model qwen2.5-coder:3b

Then register http://127.0.0.1:9100 as a worker with a node manifest whose
capabilities cover the model (layers and bytes), as ``gateway_e2e.sh`` does in
real mode.

Security note: this is a plain-HTTP helper intended for localhost / lab use.
Do not expose it without TLS and authentication in front of it.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

UPSTREAM = "http://127.0.0.1:11434"
MODEL = "qwen2.5-coder:3b"
STARTED = time.time()


def _post_json(url: str, payload: dict[str, Any], timeout: float) -> tuple[int, Any, str]:
    body = json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": "application/json", "Accept": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read().decode("utf-8", "replace")
            return response.status, _parse_json(raw), raw
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace")
        return exc.code, _parse_json(raw), raw
    except urllib.error.URLError as exc:
        return 502, {"error": {"message": f"upstream unreachable: {exc.reason}", "type": "upstream_error"}}, ""


def _get_json(url: str, timeout: float) -> tuple[int, Any, str]:
    request = urllib.request.Request(url, headers={"Accept": "application/json"}, method="GET")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read().decode("utf-8", "replace")
            return response.status, _parse_json(raw), raw
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace")
        return exc.code, _parse_json(raw), raw
    except urllib.error.URLError as exc:
        return 502, {"error": {"message": f"upstream unreachable: {exc.reason}", "type": "upstream_error"}}, ""


def _parse_json(raw: str) -> Any:
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return {"error": {"message": "upstream returned invalid JSON", "type": "upstream_error"}}


def _openai_response(job: dict[str, Any], upstream: dict[str, Any]) -> dict[str, Any]:
    choices = upstream.get("choices") or []
    if not choices:
        message = (upstream.get("error") or {}).get("message") or "upstream returned no choices"
        raise ValueError(message)
    first = choices[0] or {}
    delta = first.get("message") or first.get("delta") or {}
    content = delta.get("content") or ""
    if not isinstance(content, str):
        content = json.dumps(delta, ensure_ascii=False)
    usage = upstream.get("usage") or {}
    if not isinstance(usage, dict):
        usage = {}
    prompt_tokens = int(usage.get("prompt_tokens") or 0)
    completion_tokens = int(usage.get("completion_tokens") or 0)
    if prompt_tokens == 0 or completion_tokens == 0:
        # Ollama exposes counters under different names; map them when present.
        prompt_tokens = int(usage.get("prompt_eval_count") or prompt_tokens)
        completion_tokens = int(usage.get("eval_count") or completion_tokens)
    if prompt_tokens <= 0 or completion_tokens <= 0:
        prompt_tokens = max(1, len(str(job.get("messages", ""))) // 4)
        completion_tokens = max(1, len(content) // 4)
    total = int(usage.get("total_tokens") or 0) or prompt_tokens + completion_tokens
    return {
        "id": upstream.get("id") or f"realworker-{int(time.time())}",
        "object": "chat.completion",
        "created": int(time.time()),
        "model": job.get("model_digest") or MODEL,
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": content},
                "finish_reason": first.get("finish_reason") or "stop",
            }
        ],
        "usage": {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": total,
        },
    }


class Handler(BaseHTTPRequestHandler):
    server_version = "MohawkRealWorker/1.0.0"

    def log_message(self, fmt: str, *args: Any) -> None:  # noqa: A003
        print(f"{self.address_string()} {fmt % args}", flush=True)

    def _json(self, status: int, payload: Any) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0"))
        if length <= 0:
            return {}
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            return {}
        return data if isinstance(data, dict) else {}

    def do_GET(self) -> None:  # noqa: N802
        if self.path == "/health":
            status, payload, _ = _get_json(f"{UPSTREAM}/api/tags", 3.0)
            if status != 200 or not isinstance(payload, dict) or "models" not in payload:
                self._json(503, {"status": "unhealthy", "upstream": UPSTREAM})
                return
            self._json(200, {"status": "ok", "upstream": UPSTREAM, "model": MODEL})
        elif self.path == "/version":
            self._json(200, {"name": "mohawk-fabric-real-worker", "version": "1.0.0", "engine": "upstream", "upstream": UPSTREAM, "model": MODEL})
        elif self.path == "/v1/models":
            status, payload, _ = _get_json(f"{UPSTREAM}/api/tags", 5.0)
            if status != 200:
                self._json(502, {"error": {"message": "upstream unavailable", "type": "upstream_error"}})
                return
            models = [
                {"id": m.get("name") or m.get("model"), "object": "model", "created": int(time.time()), "owned_by": "upstream"}
                for m in (payload.get("models") or [])
                if isinstance(m, dict)
            ]
            self._json(200, {"object": "list", "data": models})
        else:
            self._json(404, {"error": {"message": "not found", "type": "invalid_request_error"}})

    def do_POST(self) -> None:  # noqa: N802
        if self.path == "/v1/inference":
            return self._inference()
        if self.path == "/v1/chat/completions":
            return self._chat_completions()
        self._json(404, {"error": {"message": "not found", "type": "invalid_request_error"}})

    def _upstream_chat(self, job: dict[str, Any], stream: bool) -> tuple[int, Any, str]:
        messages = job.get("messages") or []
        if not isinstance(messages, list) or not messages:
            return 400, {"error": {"message": "messages must be a non-empty array", "type": "invalid_request_error"}}, ""
        payload: dict[str, Any] = {
            "model": MODEL,
            "messages": messages,
            "max_tokens": int(job.get("max_tokens") or 256),
            "temperature": 0,
            "stream": stream,
        }
        return _post_json(f"{UPSTREAM}/v1/chat/completions", payload, float(job.get("timeout_ms") or 120000) / 1000.0)

    def _inference(self) -> None:
        job = self._read_json()
        if job.get("stream"):
            return self._stream(job)
        status, upstream, _ = self._upstream_chat(job, stream=False)
        if status != 200 or not isinstance(upstream, dict) or "choices" not in upstream:
            self._json(status if 400 <= status < 600 else 502, upstream if isinstance(upstream, dict) else {"error": str(upstream)})
            return
        try:
            self._json(200, _openai_response(job, upstream))
        except ValueError as exc:
            self._json(502, {"error": {"message": str(exc), "type": "upstream_error"}})

    def _stream(self, job: dict[str, Any]) -> None:
        payload: dict[str, Any] = {
            "model": MODEL,
            "messages": job.get("messages") or [],
            "max_tokens": int(job.get("max_tokens") or 256),
            "temperature": 0,
            "stream": True,
        }
        body = json.dumps(payload).encode("utf-8")
        request = urllib.request.Request(
            f"{UPSTREAM}/v1/chat/completions",
            data=body,
            headers={"Content-Type": "application/json", "Accept": "text/event-stream"},
            method="POST",
        )
        try:
            response = urllib.request.urlopen(request, timeout=float(job.get("timeout_ms") or 120000) / 1000.0)
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", "replace")
            self._json(exc.code, _parse_json(raw))
            return
        except urllib.error.URLError as exc:
            self._json(502, {"error": {"message": f"upstream unreachable: {exc.reason}", "type": "upstream_error"}})
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        # No keep-alive: HTTP/1.0 default closes the response after the handler
        # returns, which delimits the SSE stream for clients that do not see
        # an explicit terminator. (Adding keep-alive here would hang clients.)
        self.end_headers()
        buffer = b""
        sent_done = False
        try:
            while True:
                chunk = response.read(4096)
                if not chunk:
                    break
                buffer += chunk
                while b"\n\n" in buffer:
                    block, buffer = buffer.split(b"\n\n", 1)
                    for line in block.decode("utf-8", "replace").splitlines():
                        if line.startswith("data:") and "[DONE]" in line:
                            self.wfile.write((line + "\n\n").encode())
                            sent_done = True
                        elif line.startswith("data:"):
                            self.wfile.write((line + "\n\n").encode())
                self.wfile.flush()
            if buffer.strip():
                for line in buffer.decode("utf-8", "replace").splitlines():
                    if line.startswith("data:") and "[DONE]" in line:
                        self.wfile.write((line + "\n\n").encode())
                        sent_done = True
                    elif line.startswith("data:"):
                        self.wfile.write((line + "\n\n").encode())
        finally:
            response.close()
        if not sent_done:
            self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()

    def _chat_completions(self) -> None:
        body = self._read_json()
        job = {
            "schema": "mohawk.inference_job",
            "job_id": "adapter",
            "plan_id": "adapter",
            "model_digest": body.get("model") or MODEL,
            "messages": body.get("messages") or [],
            "max_tokens": int(body.get("max_tokens") or 256),
            "stream": bool(body.get("stream")),
            "timeout_ms": 120000,
            "priority": 0,
        }
        if job["stream"]:
            return self._stream(job)
        status, upstream, _ = self._upstream_chat(job, stream=False)
        if status != 200 or not isinstance(upstream, dict) or "choices" not in upstream:
            self._json(status if 400 <= status < 600 else 502, upstream if isinstance(upstream, dict) else {"error": str(upstream)})
            return
        try:
            self._json(200, _openai_response(job, upstream))
        except ValueError as exc:
            self._json(502, {"error": {"message": str(exc), "type": "upstream_error"}})


def main() -> None:
    global UPSTREAM, MODEL
    parser = argparse.ArgumentParser(description="Mohawk Fabric real inference bridge worker (translator only)")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=9100)
    parser.add_argument("--upstream", default="http://127.0.0.1:11434", help="OpenAI-compatible upstream base URL")
    parser.add_argument("--model", default="qwen2.5-coder:3b", help="model name to request from the upstream")
    args = parser.parse_args()
    UPSTREAM = args.upstream.rstrip("/")
    MODEL = args.model
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"real bridge worker listening on http://{args.host}:{args.port} upstream={UPSTREAM} model={MODEL}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
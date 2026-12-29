#!/usr/bin/env python3
"""Demo mock inference worker for Mohawk Fabric packaging tests.

Speaks the OpenAI HTTP API on /v1/chat/completions and /v1/models, plus
/health and /version. It is a deterministic stub, not an inference engine:
it returns an echo of the last user message so that routing, auth, and
plumbing can be exercised without a llama.cpp build or model weights.

With stream=true it emits a slow OpenAI-compatible SSE stream so packaging
gates can prove the Gateway relays chunks incrementally instead of buffering
the upstream response until completion.

It does NOT implement ggml-rpc (the binary protocol llama.cpp workers use
for tensor split). Real split workers must be llama.cpp builds serving the
contract's HTTP/OpenAI surface or the documented ggml-rpc endpoint.

No model weights are bundled or downloaded.
"""

from __future__ import annotations

import argparse
import json
import itertools
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

MODEL = "mock-local"
COUNTER = itertools.count(1)
STREAM_CHUNKS = 6
STREAM_DELAY = 0.3


def _json(handler: BaseHTTPRequestHandler, status: int, payload: Any) -> None:
    body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json")
    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    handler.wfile.write(body)


class Handler(BaseHTTPRequestHandler):
    server_version = "MohawkMockWorker/1.0.0"

    def log_message(self, fmt: str, *args: Any) -> None:  # noqa: A003
        print(f"{self.address_string()} {fmt % args}", flush=True)

    def do_GET(self) -> None:  # noqa: N802
        if self.path == "/health":
            return _json(self, 200, {"status": "ok"})
        if self.path == "/version":
            return _json(
                self,
                200,
                {
                    "name": "mohawk-fabric-mock-worker",
                    "version": "1.0.0",
                    "engine": "mock",
                    "model": MODEL,
                },
            )
        if self.path == "/v1/models":
            return _json(
                self,
                200,
                {
                    "object": "list",
                    "data": [
                        {
                            "id": MODEL,
                            "object": "model",
                            "created": int(time.time()),
                            "owned_by": "mohawk-fabric",
                        }
                    ],
                },
            )
        return _json(self, 404, {"error": {"message": "not found", "type": "invalid_request_error"}})

    def do_POST(self) -> None:  # noqa: N802
        if self.path == "/v1/inference":
            # Gateway bridge contract: mohawk.inference_job, answered with an
            # OpenAI-shaped completion.
            return self._inference()
        if self.path == "/v1/chat/completions":
            return self._chat_completions()
        if self.path == "/v1/completions":
            return self._completions()
        return _json(self, 404, {"error": {"message": "not found", "type": "invalid_request_error"}})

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

    def _inference(self) -> None:
        body = self._read_json()
        messages = body.get("messages")
        content = ""
        if isinstance(messages, list) and messages:
            last = messages[-1]
            if isinstance(last, dict):
                value = last.get("content")
                content = value if isinstance(value, str) else json.dumps(last, ensure_ascii=False)
            elif isinstance(last, str):
                content = last
        prompt_tokens = max(1, len(content) // 4)
        completion_tokens = max(1, len(content) // 4 + 1)
        request_id = f"mockinfer-{next(COUNTER)}"
        if body.get("stream") is True:
            return self._stream_sse(content, request_id)
        return _json(
            self,
            200,
            {
                "id": request_id,
                "object": "chat.completion",
                "created": int(time.time()),
                "model": body.get("model") or MODEL,
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": f"mock-worker echo: {content}"},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {
                    "prompt_tokens": prompt_tokens,
                    "completion_tokens": completion_tokens,
                    "total_tokens": prompt_tokens + completion_tokens,
                },
            },
        )

    def _chat_completions(self) -> None:
        body = self._read_json()
        messages = body.get("messages")
        if not isinstance(messages, list) or not messages:
            return _json(
                self,
                400,
                {
                    "error": {"message": "messages must be a non-empty array", "type": "invalid_request_error"},
                },
            )
        last = messages[-1]
        content = last.get("content") if isinstance(last, dict) else None
        if not isinstance(content, str):
            content = json.dumps(last, ensure_ascii=False) if not isinstance(last, str) else last
        request_id = f"mockchat-{next(COUNTER)}"
        if body.get("stream") is True:
            return self._stream_sse(content, request_id)
        prompt_tokens = max(1, len(content) // 4)
        completion_tokens = max(1, len(content) // 4 + 1)
        return _json(
            self,
            200,
            {
                "id": request_id,
                "object": "chat.completion",
                "created": int(time.time()),
                "model": body.get("model") or MODEL,
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": f"mock-worker echo: {content}"},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {
                    "prompt_tokens": prompt_tokens,
                    "completion_tokens": completion_tokens,
                    "total_tokens": prompt_tokens + completion_tokens,
                },
            },
        )

    def _stream_sse(self, content: str, request_id: str) -> None:
        """Emit a slow SSE stream so incremental Gateway delivery is observable."""
        full = f"mock-worker echo: {content}"
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "keep-alive")
        self.end_headers()
        step = max(1, len(full) // STREAM_CHUNKS)
        for index in range(STREAM_CHUNKS):
            start = index * step
            end = len(full) if index == STREAM_CHUNKS - 1 else start + step
            if start >= end:
                continue
            payload = {
                "id": request_id,
                "object": "chat.completion.chunk",
                "created": int(time.time()),
                "model": MODEL,
                "choices": [
                    {
                        "index": 0,
                        "delta": {"content": full[start:end]},
                        "finish_reason": None,
                    }
                ],
            }
            self.wfile.write(f"data: {json.dumps(payload, separators=(',', ':'))}\n\n".encode("utf-8"))
            self.wfile.flush()
            time.sleep(STREAM_DELAY)
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()

    def _completions(self) -> None:
        body = self._read_json()
        prompt = body.get("prompt")
        if not isinstance(prompt, str):
            return _json(
                self,
                400,
                {"error": {"message": "prompt must be a string", "type": "invalid_request_error"}},
            )
        return _json(
            self,
            200,
            {
                "id": f"mockcmp-{next(COUNTER)}",
                "object": "text_completion",
                "created": int(time.time()),
                "model": body.get("model") or MODEL,
                "choices": [{"text": f"mock-worker echo: {prompt}", "index": 0, "finish_reason": "stop"}],
                "usage": {
                    "prompt_tokens": max(1, len(prompt) // 4),
                    "completion_tokens": max(1, len(prompt) // 4 + 1),
                },
            },
        )


def main() -> None:
    global MODEL
    parser = argparse.ArgumentParser(description="Mohawk Fabric mock inference worker (demo only)")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=9000)
    parser.add_argument("--model", default="mock-local")
    args = parser.parse_args()
    MODEL = args.model
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"mock worker listening on http://{args.host}:{args.port} model={MODEL}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
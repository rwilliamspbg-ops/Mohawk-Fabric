#!/usr/bin/env python3
"""Deterministic mock Gateway for offline SDK and contract tests.

This is a test double, not a product Gateway. It speaks only the stable v1
subset documented in docs/SDK.md, and adds internal test hooks:
``GET /__mock/stats`` (request counters) and startup flags
``--fail-first-chats`` / ``--omit-status``.

Stdlib only. Prints a JSON line ``{"url": "..."}`` on stdout and serves until
terminated. With ``--port 0`` the OS picks a free port.
"""

from __future__ import annotations

import argparse
import json
import os
import signal
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MOCK_VERSION = "0.4.0-mock"
CONTRACT_VERSION = "1.0.0"
MODEL_ID = "mock-model"
CREATED = 1767225600  # fixed so responses are deterministic


def _reply(messages: list[dict], max_tokens: int) -> str:
    last = ""
    for message in reversed(messages):
        if message.get("role") in {"user", "assistant"} and message.get("content"):
            last = str(message["content"])
            break
    lines = [
        "Mock reply: " + (last[:160] if last else "hello"),
        f"Received {len(messages)} message(s) from the Mohawk Fabric mock.",
        "This text comes from the test mock Gateway, not from a language model.",
    ]
    text = "\n\n".join(lines)
    words = text.split(" ")
    if len(words) > max_tokens:
        text = " ".join(words[:max_tokens])
    return text


def _usage(messages: list[dict], reply: str) -> dict:
    prompt = sum(len(str(m.get("content", "")).split()) + 1 for m in messages)
    completion = len(reply.split())
    return {"prompt_tokens": prompt, "completion_tokens": completion, "total_tokens": prompt + completion}


def _completion_object(messages: list[dict], max_tokens: int, model: str) -> dict:
    reply = _reply(messages, max_tokens)
    usage = _usage(messages, reply)
    return {
        "id": "chatcmpl-mock-1",
        "object": "chat.completion",
        "created": CREATED,
        "model": model,
        "choices": [{
            "index": 0,
            "message": {"role": "assistant", "content": reply},
            "finish_reason": "stop",
        }],
        "usage": usage,
    }


def _stream_chunks(messages: list[dict], max_tokens: int, model: str) -> list[dict]:
    reply = _reply(messages, max_tokens)
    usage = _usage(messages, reply)
    chunks: list[dict] = [{
        "id": "chatcmpl-mock-1",
        "object": "chat.completion.chunk",
        "created": CREATED,
        "model": model,
        "choices": [{"index": 0, "delta": {"role": "assistant"}, "finish_reason": None}],
    }]
    words = reply.split(" ")
    for start in range(0, len(words), 8):
        piece = " ".join(words[start:start + 8])
        chunks.append({
            "id": "chatcmpl-mock-1",
            "object": "chat.completion.chunk",
            "created": CREATED,
            "model": model,
            "choices": [{"index": 0, "delta": {"content": piece + (" " if start + 8 < len(words) else "")},
                         "finish_reason": None}],
        })
    chunks.append({
        "id": "chatcmpl-mock-1",
        "object": "chat.completion.chunk",
        "created": CREATED,
        "model": model,
        "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
        "usage": usage,
    })
    return chunks


class MockServer(ThreadingHTTPServer):
    daemon_threads = True
    protocol_version = "HTTP/1.1"

    def __init__(self, addr, *, api_key: str | None, fail_first_chats: int, omit_status: bool):
        super().__init__(addr, Handler)
        self.api_key = api_key
        self.fail_first_chats = fail_first_chats
        self.omit_status = omit_status
        self.requests = 0
        self.chat_attempts = 0
        self.chat_200 = 0
        self.chat_failures = 0
        self.auth_failures = 0


class Handler(BaseHTTPRequestHandler):
    server: MockServer

    def log_message(self, *args):
        pass

    def _send_json(self, status: int, payload: dict, headers: dict[str, str] | None = None) -> None:
        body = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def _error(self, status: int, message: str, code: str, error_type: str,
               headers: dict[str, str] | None = None) -> None:
        self._send_json(status, {"error": {
            "message": message, "type": error_type, "param": None, "code": code,
        }}, headers)

    def _authorized(self) -> bool:
        if self.server.api_key is None:
            return True
        return self.headers.get("Authorization", "") == f"Bearer {self.server.api_key}"

    def _require_auth(self) -> bool:
        if self._authorized():
            return True
        self.server.auth_failures += 1
        self._error(401, "Missing or invalid API key", "invalid_api_key",
                    "authentication_error", {"WWW-Authenticate": 'Bearer realm="mohawk-fabric"'})
        return False

    def do_GET(self) -> None:
        self.server.requests += 1
        path = self.path.split("?", 1)[0]
        if path == "/health":
            self._send_json(200, {"status": "ok", "version": MOCK_VERSION,
                                 "contract_version": CONTRACT_VERSION})
            return
        if path == "/version":
            self._send_json(200, {
                "name": "Mohawk Fabric",
                "version": MOCK_VERSION,
                "contract_version": CONTRACT_VERSION,
                "default_transport": "ggml-rpc",
                "plugin": "disabled",
            })
            return
        if path == "/__mock/stats":
            self._send_json(200, {
                "requests": self.server.requests,
                "chat_attempts": self.server.chat_attempts,
                "chat_200": self.server.chat_200,
                "chat_failures": self.server.chat_failures,
                "auth_failures": self.server.auth_failures,
            })
            return
        if not self._require_auth():
            return
        if path == "/v1/models":
            self._send_json(200, {"object": "list", "data": [{
                "id": MODEL_ID, "object": "model", "created": CREATED, "owned_by": "mohawk",
            }]})
            return
        if self.server.omit_status:
            self._error(404, "Not found", "not_found", "invalid_request_error")
            return
        if path == "/api/nodes":
            self._send_json(200, {"nodes": [{
                "node_id": "mock-node-01", "status": "ready",
                "layer_start": 0, "layer_end": 1, "transport": "ggml-rpc",
            }]})
            return
        if path == "/api/federation/status":
            self._send_json(200, {"enabled": False, "state": "research_beta", "round_id": None})
            return
        if path == "/api/plugin/status":
            self._send_json(200, {"configured": False, "transport": "ggml-rpc",
                                 "note": "optional AF_XDP plugin is not configured; core runs without it"})
            return
        self._error(404, "Not found", "not_found", "invalid_request_error")

    def do_POST(self) -> None:
        self.server.requests += 1
        path = self.path.split("?", 1)[0]
        if path != "/v1/chat/completions":
            self._error(404, "Not found", "not_found", "invalid_request_error")
            return
        if not self._require_auth():
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length else b"{}"
            payload = json.loads(raw or b"{}")
        except Exception:
            self._error(400, "Invalid JSON body", "invalid_request_error",
                        "invalid_request_error")
            return
        self.server.chat_attempts += 1
        if self.server.chat_attempts <= self.server.fail_first_chats:
            self.server.chat_failures += 1
            self._error(503, "mock unavailable (fail-closed test)", "unavailable",
                        "service_unavailable_error", {"Retry-After": "1"})
            return
        messages = payload.get("messages")
        if not isinstance(messages, list) or not messages:
            self._error(400, "messages must be a non-empty array", "invalid_request_error",
                        "invalid_request_error")
            return
        max_tokens = int(payload.get("max_tokens", 128) or 128)
        if max_tokens < 1:
            self._error(400, "max_tokens must be >= 1", "invalid_request_error",
                        "invalid_request_error")
            return
        model = str(payload.get("model") or MODEL_ID)
        if payload.get("stream"):
            self.server.chat_200 += 1
            self._send_stream(messages, max_tokens, model)
            return
        self.server.chat_200 += 1
        self._send_json(200, _completion_object(messages, max_tokens, model))

    def _send_stream(self, messages: list[dict], max_tokens: int, model: str) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "keep-alive")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        for chunk in _stream_chunks(messages, max_tokens, model):
            data = ("data: " + json.dumps(chunk, separators=(",", ":")) + "\n\n").encode("utf-8")
            self.wfile.write(f"{len(data):X}\r\n".encode() + data + b"\r\n")
        done = b"data: [DONE]\n\n"
        self.wfile.write(f"{len(done):X}\r\n".encode() + done + b"\r\n0\r\n\r\n")
        self.wfile.flush()

    def _method_not_allowed(self) -> None:
        self.server.requests += 1
        self._error(405, "Method not allowed", "method_not_allowed",
                    "invalid_request_error", {"Allow": "GET, POST"})

    do_PUT = _method_not_allowed
    do_PATCH = _method_not_allowed
    do_DELETE = _method_not_allowed


def main() -> int:
    parser = argparse.ArgumentParser(description="Mohawk Fabric mock Gateway (test double)")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--api-key", default=os.environ.get("MAHWAWK_MOCK_API_KEY") or None)
    parser.add_argument("--fail-first-chats", type=int, default=0)
    parser.add_argument("--omit-status", action="store_true",
                        help="return 404 for /api/nodes, /api/federation/status, /api/plugin/status")
    args = parser.parse_args()

    server = MockServer((args.host, args.port), api_key=args.api_key,
                        fail_first_chats=max(0, args.fail_first_chats),
                        omit_status=args.omit_status)
    print(json.dumps({"url": f"http://{args.host}:{server.server_address[1]}",
                     "mock": True, "contract_version": CONTRACT_VERSION}), flush=True)

    def _stop(_signum, _frame):
        server.shutdown()

    signal.signal(signal.SIGINT, _stop)
    signal.signal(signal.SIGTERM, _stop)
    try:
        server.serve_forever(poll_interval=0.2)
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

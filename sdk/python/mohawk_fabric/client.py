"""Thin HTTP client for the Mohawk Fabric Gateway API (stable v1 subset).

Only the Python standard library is used. The client never retries a
chat-completion request: a 503 is returned to the caller as-is so
the caller can apply an explicit, observable policy.
"""

from __future__ import annotations

import json
import socket
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any, Iterator, Mapping, Sequence

from .errors import ApiError, ContractError, TransportError

DEFAULT_MODEL = "mock-model"
CHAT_PATH = "/v1/chat/completions"


@dataclass(frozen=True)
class ChatMessage:
    role: str
    content: str

    def to_dict(self) -> dict[str, str]:
        return {"role": self.role, "content": self.content}


_VALID_ROLES = {"system", "user", "assistant", "tool"}


def validate_messages(messages: Sequence[ChatMessage | Mapping[str, str]]) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    for index, item in enumerate(messages):
        if isinstance(item, Mapping):
            role = item.get("role")
            content = item.get("content")
        else:
            role, content = item.role, item.content
        if role not in _VALID_ROLES:
            raise ContractError(f"messages[{index}].role: unsupported value {role!r}")
        if not isinstance(content, str):
            raise ContractError(f"messages[{index}].content: expected string")
        out.append({"role": role, "content": content})
    if not out:
        raise ContractError("messages: must contain at least one message")
    return out


@dataclass(frozen=True)
class Usage:
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int


@dataclass(frozen=True)
class Choice:
    index: int
    message: ChatMessage
    finish_reason: str | None


@dataclass(frozen=True)
class ChatCompletion:
    id: str
    object: str
    created: int
    model: str
    choices: tuple[Choice, ...]
    usage: Usage

    @property
    def text(self) -> str:
        if not self.choices:
            return ""
        return self.choices[0].message.content


@dataclass(frozen=True)
class Delta:
    role: str | None = None
    content: str | None = None


@dataclass(frozen=True)
class StreamChoice:
    index: int
    delta: Delta
    finish_reason: str | None


@dataclass(frozen=True)
class StreamChunk:
    id: str
    object: str
    created: int
    model: str
    choices: tuple[StreamChoice, ...]
    usage: Usage | None = None


class Client:
    """Gateway client.

    Parameters
    ----------
    base_url:
        Gateway origin, e.g. ``http://127.0.0.1:8000``. Trailing slash ignored.
    api_key:
        Optional API key sent as ``Authorization: Bearer <key>``. When omitted
        the Gateway must allow unauthenticated requests.
    timeout:
        Per-request timeout in seconds (default 30).
    model:
        Default model id for chat requests (default ``mock-model``).
    """

    def __init__(self, base_url: str = "http://127.0.0.1:8000", *,
                 api_key: str | None = None, timeout: float = 30.0,
                 model: str = DEFAULT_MODEL):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.timeout = timeout
        self.model = model

    def _headers(self, extra: Mapping[str, str] | None = None) -> dict[str, str]:
        headers = {"Accept": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        if extra:
            headers.update(extra)
        return headers

    def _request(self, method: str, path: str, *, body: Mapping[str, Any] | None = None,
                 headers: Mapping[str, str] | None = None) -> tuple[int, dict[str, str], bytes]:
        data = None if body is None else json.dumps(body, separators=(",", ":")).encode("utf-8")
        request = urllib.request.Request(
            self.base_url + path, data=data, method=method,
            headers=self._headers(headers),
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                return response.status, dict(response.headers), response.read()
        except urllib.error.HTTPError as exc:
            return exc.code, dict(exc.headers), exc.read()
        except (urllib.error.URLError, socket.timeout, TimeoutError) as exc:
            raise TransportError(f"cannot reach {self.base_url}: {exc}") from exc

    def _json(self, method: str, path: str, *, body: Mapping[str, Any] | None = None,
              headers: Mapping[str, str] | None = None) -> dict[str, Any]:
        status, response_headers, raw = self._request(method, path, body=body, headers=headers)
        if status >= 400:
            raise ApiError.from_http(status, raw, response_headers)
        try:
            payload = json.loads(raw)
        except Exception as exc:
            raise TransportError(f"Gateway returned non-JSON ({status}): {raw[:200]!r}") from exc
        if not isinstance(payload, dict):
            raise TransportError(f"Gateway returned non-object JSON ({status})")
        return payload

    def health(self) -> dict[str, Any]:
        """GET /health (liveness; public even when API keys are enabled)."""
        return self._json("GET", "/health")

    def version(self) -> dict[str, Any]:
        """GET /version."""
        return self._json("GET", "/version")

    def list_models(self) -> list[dict[str, Any]]:
        """GET /v1/models; returns the ``data`` array."""
        payload = self._json("GET", "/v1/models")
        data = payload.get("data")
        if not isinstance(data, list):
            raise TransportError("/v1/models: missing 'data' array")
        return [item for item in data if isinstance(item, dict)]

    def model_ids(self) -> list[str]:
        return [str(item.get("id")) for item in self.list_models() if item.get("id")]

    def chat_completion(self, messages: Sequence[ChatMessage | Mapping[str, str]], *,
                        model: str | None = None, max_tokens: int = 128,
                        temperature: float | None = None, top_p: float | None = None,
                        stop: Sequence[str] | None = None) -> ChatCompletion:
        """Non-streaming chat completion."""
        body: dict[str, Any] = {
            "model": model or self.model,
            "messages": validate_messages(messages),
            "max_tokens": max_tokens,
            "stream": False,
        }
        if temperature is not None:
            body["temperature"] = temperature
        if top_p is not None:
            body["top_p"] = top_p
        if stop is not None:
            body["stop"] = list(stop)
        payload = self._json("POST", CHAT_PATH, body=body)
        return _parse_completion(payload)

    def chat_stream(self, messages: Sequence[ChatMessage | Mapping[str, str]], *,
                    model: str | None = None, max_tokens: int = 128,
                    temperature: float | None = None) -> Iterator[StreamChunk]:
        """Stream SSE chunks. Yields parsed ``StreamChunk`` values."""
        body: dict[str, Any] = {
            "model": model or self.model,
            "messages": validate_messages(messages),
            "max_tokens": max_tokens,
            "stream": True,
        }
        if temperature is not None:
            body["temperature"] = temperature
        request = urllib.request.Request(
            self.base_url + CHAT_PATH, data=json.dumps(body, separators=(",", ":")).encode("utf-8"),
            method="POST", headers=self._headers({"Accept": "text/event-stream"}),
        )
        try:
            response = urllib.request.urlopen(request, timeout=self.timeout)
        except urllib.error.HTTPError as exc:
            raise ApiError.from_http(exc.code, exc.read(), exc.headers) from exc
        except (urllib.error.URLError, socket.timeout, TimeoutError) as exc:
            raise TransportError(f"cannot reach {self.base_url}: {exc}") from exc
        try:
            for raw_line in response:
                line = raw_line.decode("utf-8", errors="replace").strip()
                if not line.startswith("data:"):
                    continue
                payload = line[len("data:"):].strip()
                if payload == "[DONE]":
                    return
                try:
                    chunk = json.loads(payload)
                except Exception as exc:
                    raise TransportError(f"malformed SSE data: {payload[:120]!r}") from exc
                yield _parse_stream_chunk(chunk)
        finally:
            response.close()

    def chat_stream_text(self, messages: Sequence[ChatMessage | Mapping[str, str]], **kwargs: Any) -> str:
        """Convenience: stream and concatenate assistant content."""
        parts: list[str] = []
        for chunk in self.chat_stream(messages, **kwargs):
            for choice in chunk.choices:
                if choice.delta and choice.delta.content:
                    parts.append(choice.delta.content)
        return "".join(parts)

    def _optional(self, path: str) -> dict[str, Any] | None:
        try:
            return self._json("GET", path)
        except ApiError as exc:
            if exc.status in {404, 405}:
                return None
            raise

    def nodes(self) -> list[dict[str, Any]] | None:
        """GET /api/nodes (beta). Returns None when the Gateway does not expose it."""
        payload = self._optional("/api/nodes")
        if payload is None:
            return None
        data = payload.get("nodes")
        return [item for item in data if isinstance(item, dict)] if isinstance(data, list) else None

    def federation_status(self) -> dict[str, Any] | None:
        """GET /api/federation/status. Returns None when not exposed."""
        return self._optional("/api/federation/status")

    def plugin_status(self) -> dict[str, Any] | None:
        """GET /api/plugin/status. Returns None when not exposed."""
        return self._optional("/api/plugin/status")

    def __enter__(self) -> "Client":
        return self

    def __exit__(self, *exc: object) -> None:
        return None


def _parse_completion(payload: Mapping[str, Any]) -> ChatCompletion:
    choices_raw = payload.get("choices")
    if not isinstance(choices_raw, list) or not choices_raw:
        raise TransportError("chat completion: missing choices")
    choices: list[Choice] = []
    for index, item in enumerate(choices_raw):
        if not isinstance(item, dict):
            raise TransportError("chat completion: malformed choice")
        message = item.get("message") or {}
        choices.append(Choice(
            index=int(item.get("index", index)),
            message=ChatMessage(role=str(message.get("role", "assistant")),
                               content=str(message.get("content", ""))),
            finish_reason=item.get("finish_reason"),
        ))
    usage_raw = payload.get("usage") or {}
    usage = Usage(
        prompt_tokens=int(usage_raw.get("prompt_tokens", 0)),
        completion_tokens=int(usage_raw.get("completion_tokens", 0)),
        total_tokens=int(usage_raw.get("total_tokens", 0)),
    )
    return ChatCompletion(
        id=str(payload.get("id", "")),
        object=str(payload.get("object", "chat.completion")),
        created=int(payload.get("created", 0)),
        model=str(payload.get("model", "")),
        choices=tuple(choices),
        usage=usage,
    )


def _parse_stream_chunk(payload: Mapping[str, Any]) -> StreamChunk:
    choices: list[StreamChoice] = []
    for index, item in enumerate(payload.get("choices") or []):
        if not isinstance(item, dict):
            continue
        delta = item.get("delta") or {}
        choices.append(StreamChoice(
            index=int(item.get("index", index)),
            delta=Delta(role=delta.get("role"), content=delta.get("content")),
            finish_reason=item.get("finish_reason"),
        ))
    usage_raw = payload.get("usage")
    usage = None
    if isinstance(usage_raw, dict):
        usage = Usage(
            prompt_tokens=int(usage_raw.get("prompt_tokens", 0)),
            completion_tokens=int(usage_raw.get("completion_tokens", 0)),
            total_tokens=int(usage_raw.get("total_tokens", 0)),
        )
    return StreamChunk(
        id=str(payload.get("id", "")),
        object=str(payload.get("object", "chat.completion.chunk")),
        created=int(payload.get("created", 0)),
        model=str(payload.get("model", "")),
        choices=tuple(choices),
        usage=usage,
    )

"""Error types for the Mohawk Fabric SDK.

The SDK does not retry POST /v1/chat/completions. A 503 is returned to the
caller as-is so the operator can decide whether to fail closed or retry
explicitly (see docs/SDK.md).
"""

from __future__ import annotations

import json


class MohawkError(Exception):
    """Base class for SDK errors."""


class ContractError(MohawkError, ValueError):
    """A document violates the bridge contract v1.0.0 or the client's input rules."""


class TransportError(MohawkError, ConnectionError):
    """The Gateway could not be reached or the connection failed."""


class ApiError(MohawkError):
    """The Gateway responded with a non-2xx status.

    Deliberately carries no retry logic. ``status == 503`` means the Gateway
    could not serve the request (for example no worker); the caller must not
    assume the request was not processed, so retries are an explicit policy.
    """

    def __init__(self, status: int, message: str, *, code: str | None = None,
                 error_type: str | None = None, param: str | None = None,
                 body: str | None = None, headers: dict[str, str] | None = None):
        super().__init__(f"HTTP {status}: {message}")
        self.status = status
        self.code = code
        self.error_type = error_type
        self.param = param
        self.body = body
        self.headers = headers or {}

    @classmethod
    def from_http(cls, status: int, body: bytes, headers) -> "ApiError":
        text = body.decode("utf-8", errors="replace")
        payload = None
        try:
            payload = json.loads(text)
        except Exception:
            payload = None
        message = text
        code = error_type = param = None
        if isinstance(payload, dict):
            err = payload.get("error")
            if isinstance(err, dict):
                message = str(err.get("message") or message)
                code = err.get("code")
                error_type = err.get("type")
                param = err.get("param")
        hdrs = {k.lower(): v for k, v in dict(headers).items()}
        return cls(status, message, code=code, error_type=error_type, param=param,
                   body=text, headers=hdrs)

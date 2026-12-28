"""Canonical JSON helpers.

Canonical form: UTF-8, object keys recursively sorted, no insignificant
whitespace, ASCII left unescaped. The bridge examples are canonical in
key order; the SDK re-serializes parsed models in this form so round-trips
are byte-stable.
"""

from __future__ import annotations

import json
from typing import Any


def canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def canonical_bytes(value: Any) -> bytes:
    return canonical_json(value).encode("utf-8")

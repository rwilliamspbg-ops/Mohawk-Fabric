#!/usr/bin/env python3
"""Top-level worker for the Phase 3 matrix runner (process pool).

Kept in its own module so ``ProcessPoolExecutor`` can pickle the worker by
reference on Windows/spawn.  Returns a JSON-serializable record (the full
``fed_eval.run_config`` result or an error string).
"""

from __future__ import annotations

import contextlib
import io
import time
from typing import Any

import fed_eval


def run_one(cfg: dict[str, Any], verbose: bool = False) -> dict[str, Any]:
    """Run one config, capturing stdout, returning a flat record."""
    buf = io.StringIO()
    started = time.time()
    try:
        with contextlib.redirect_stdout(buf):
            result = fed_eval.run_config(cfg, verbose=verbose)
        return {
            "ok": True,
            "error": None,
            "stdout_tail": buf.getvalue()[-1000:],
            "wall_seconds": round(time.time() - started, 3),
            "result": result,
        }
    except Exception as exc:  # noqa: BLE001 - record per-run failure, keep matrix going
        return {
            "ok": False,
            "error": f"{type(exc).__name__}: {exc}",
            "stdout_tail": buf.getvalue()[-2000:],
            "wall_seconds": round(time.time() - started, 3),
            "result": None,
        }
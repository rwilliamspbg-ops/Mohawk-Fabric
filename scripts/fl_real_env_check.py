#!/usr/bin/env python3
"""Verify the reproducible FL real-env prerequisites (no full gate run).

Checks: the FL python (torch/transformers/peft/...), the llama.cpp build
(build/bin/llama-server + convert_lora_to_gguf.py), and the checked-in fixture
(tests/fixtures/fl-tiny-llama/). Exits 0 when all are present, 1 otherwise.
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
FIXTURE = REPO / "tests" / "fixtures" / "fl-tiny-llama"


def python_ok(py: str) -> bool:
    try:
        r = subprocess.run(
            [py, "-c",
             "import torch, transformers, peft, sentencepiece, huggingface_hub, safetensors; print('ok')"],
            capture_output=True, text=True, timeout=180,
        )
        return r.returncode == 0 and "ok" in r.stdout
    except (OSError, subprocess.SubprocessError):
        return False


def llama_ok(src: Path) -> bool:
    server = src / "build" / "bin" / "llama-server"
    if not server.is_file():
        server = src / "build" / "bin" / "llama-server.exe"
    converter = src / "convert_lora_to_gguf.py"
    if not converter.is_file():
        converter = src / "tools" / "llama.cpp" / "convert_lora_to_gguf.py"
    return converter.is_file() and server.is_file()


def _native_path(value: str) -> Path:
    r"""Accept MSYS-style /c/... paths on Windows (C:\...)."""
    s = str(value)
    if os.name == "nt" and len(s) > 2 and s.startswith("/") and s[1].isalpha() and s[2] == "/":
        return Path(f"{s[1].upper()}:{s[2:]}")
    return Path(s)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--venv", default=os.environ.get("FL_REAL_PYTHON", os.environ.get("FL_VENV", "/tmp/flvenv312/bin/python")),
                    help="FL python (default: $FL_REAL_PYTHON/$FL_VENV or /tmp/flvenv312/bin/python)")
    ap.add_argument("--llama-src", default=os.environ.get("FL_REAL_LLAMA_SRC", os.environ.get("LLAMA_SRC", "/home/ryan/.local/llama/src")),
                    help="llama.cpp source tree (default: $FL_REAL_LLAMA_SRC/$LLAMA_SRC or /home/ryan/.local/llama/src)")
    args = ap.parse_args()

    problems: list[str] = []
    py = _native_path(args.venv)
    if not py.is_file():
        problems.append(f"FL python missing: {py} (run: make fl-real-env)")
    elif not python_ok(args.venv):
        problems.append(f"FL python missing deps (torch/transformers/peft/...) in {py}")

    src = _native_path(args.llama_src)
    if not llama_ok(src):
        problems.append(f"llama.cpp build missing (llama-server/convert_lora_to_gguf.py) in {src} (run: make fl-llama-build)")

    for p in ("hf", "base.gguf", "SHA256SUMS"):
        if not (FIXTURE / p).exists():
            problems.append(f"fixture missing: {FIXTURE / p}")

    if problems:
        print("fl-real-env-check: FAIL")
        for p in problems:
            print(f"  - {p}")
        return 1
    print("fl-real-env-check: OK")
    print(f"  venv:      {py}")
    print(f"  llama-src: {src}")
    print(f"  fixture:   {FIXTURE}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
#!/usr/bin/env python3
"""Run the full Mohawk Fabric SDK conformance gate.

  1. the official bridge validator (hashes, schema, examples, semantics);
  2. each SDK's conformance CLI (manifest hashes, parse/canonical round-trips,
     negative mutations, Gateway smoke with the shared mock);
  3. each SDK's test suite (go test, cargo test, node --test).

Prints a table and a final JSON summary. Exits non-zero on any failure.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SDK_ROOT = HERE.parent
REPO_ROOT = SDK_ROOT.parent


def run(command: list[str], *, cwd: Path, env: dict[str, str] | None = None,
        timeout: int = 300) -> tuple[int, str, str]:
    merged = os.environ.copy()
    if env:
        merged.update(env)
    try:
        completed = subprocess.run(
            command, cwd=cwd, env=merged, capture_output=True, text=True, timeout=timeout,
        )
        return completed.returncode, completed.stdout, completed.stderr
    except subprocess.TimeoutExpired:
        return 124, "", f"timeout after {timeout}s: {' '.join(command)}"
    except FileNotFoundError as exc:
        return 127, "", f"not found: {exc}"


def extract_json(output: str) -> dict | None:
    start = output.find("{")
    if start < 0:
        return None
    try:
        value = json.loads(output[start:])
        return value if isinstance(value, dict) else None
    except json.JSONDecodeError:
        return None


def main() -> int:
    parser = argparse.ArgumentParser(description="Mohawk Fabric SDK conformance gate")
    parser.add_argument("--root", default=str(REPO_ROOT))
    parser.add_argument("--skip-tests", action="store_true", help="run only the conformance CLIs")
    args = parser.parse_args()
    root = Path(args.root).resolve()

    results: list[dict] = []
    failures: list[str] = []

    def record(sdk: str, ok: bool, detail: str, payload: dict | None = None) -> None:
        results.append({"sdk": sdk, "ok": ok, "detail": detail, **(payload or {})})
        if not ok:
            failures.append(f"{sdk}: {detail}")

    # 1. official contract validator
    code, out, err = run([sys.executable, "scripts/validate_contract.py"], cwd=root)
    record("contract-validator", code == 0, (out or err).strip()[:400], {"exit": code})

    # 2. per-SDK conformance CLIs
    commands = [
        ("python", [sys.executable, "-m", "mohawk_fabric.conformance_cli"], SDK_ROOT / "python",
         {"PYTHONPATH": str(SDK_ROOT / "python")}),
        ("go", ["go", "run", "./cmd/conformance", "--root", str(root)], SDK_ROOT / "go", None),
        ("rust", ["cargo", "run", "--offline", "--quiet", "--bin", "conformance", "--", str(root)], SDK_ROOT / "rust", None),
        ("ts", ["node", "test/conformance_cli.js"], SDK_ROOT / "ts", None),
    ]
    for sdk, command, cwd, env in commands:
        if shutil.which(command[0]) is None and not (sdk == "python" and Path(command[0]).exists()):
            record(sdk, False, f"toolchain not found: {command[0]}")
            continue
        code, out, err = run(command, cwd=cwd, env=env)
        payload = extract_json(out)
        if code != 0 or payload is None:
            record(sdk, False, (err or out).strip()[:600], {"exit": code})
            continue
        bad = payload.get("failures") or []
        ok = not bad and payload.get("examples_pass") == payload.get("examples") and payload.get("negatives_pass") == payload.get("negatives")
        record(sdk, ok, "conformance CLI", payload)
        if bad:
            failures.append(f"{sdk}: {bad}")

    # 3. per-SDK test suites
    if not args.skip_tests:
        suites = [
            ("go-tests", ["go", "test", "./..."], SDK_ROOT / "go", None),
            ("rust-tests", ["cargo", "test", "--offline"], SDK_ROOT / "rust", None),
            ("ts-tests", ["node", "--test", "--test-force-exit", "test/client.test.js"], SDK_ROOT / "ts", None),
            ("python-compile", [sys.executable, "-m", "compileall", "-q", "mohawk_fabric"], SDK_ROOT / "python", None),
        ]
        for name, command, cwd, env in suites:
            if shutil.which(command[0]) is None:
                record(name, False, f"toolchain not found: {command[0]}")
                continue
            code, out, err = run(command, cwd=cwd, env=env, timeout=600)
            output_text = (err or out).strip()
            detail = output_text.splitlines()[-1] if output_text else ""
            record(name, code == 0, detail, {"exit": code})

    print("Mohawk Fabric SDK conformance")
    print("=" * 72)
    for result in results:
        status = "PASS" if result["ok"] else "FAIL"
        extra = ""
        payload = {key: value for key, value in result.items() if key not in {"sdk", "ok", "detail"}}
        if payload.get("examples_pass") is not None:
            extra = (f" examples {payload.get('examples_pass')}/{payload.get('examples')}"
                     f" negatives {payload.get('negatives_pass')}/{payload.get('negatives')}"
                     f" integration {payload.get('integration_passed')}/{payload.get('integration_checks')}")
        print(f"[{status}] {result['sdk']:<22} {result['detail'][:80]}{extra}")
        if not result["ok"]:
            print(f"       {result['detail']}")

    summary = {
        "sdk_conformance": "pass" if not failures else "fail",
        "checks": len(results),
        "failures": failures,
        "results": results,
    }
    print("=" * 72)
    print(json.dumps({key: summary[key] for key in ("sdk_conformance", "checks", "failures")}, sort_keys=True))
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())

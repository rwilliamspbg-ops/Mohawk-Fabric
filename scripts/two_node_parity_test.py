#!/usr/bin/env python3
"""Phase 2.4: single-node vs two-worker RPC split parity test.

Runs one GGUF through two configurations using the same llama.cpp build and
the same model/prompt/max_tokens/temperature 0:

  (a) two ggml-rpc-server workers plus a llama.cpp coordinator on loopback
      (the Phase 2.1 split topology), and
  (b) a single llama-server with no RPC backend (single node, all layers local).

It compares the model id, the assistant content, and the token usage of one
chat completion from each configuration. The split leg is validated as a real
split (layers assigned to both RPC workers, non-zero model/KV buffers, clean
handshake) so a silent CPU fallback cannot produce a false pass.

Scope: API/output parity on one CPU machine over loopback. This is not a
hardware, GPU, LAN, latency, or throughput test, and this script makes no
such claims.

Exit codes:
  0  PASS under the documented criterion (default: strict content equality)
  2  usage error, or a required binary/model is missing
  3  infrastructure failure: startup timeout, the split was not actually used,
     the same-build assertion failed, or the HTTP/API contract was not met
  4  parity mismatch: at least one trial differed in model id, content, or
     usage after the run was confirmed valid

Pass/fail is a pure function of the observed responses: no tolerance window,
no fuzzy matching, no retry-on-success, and no automatic re-run that turns a
mismatch into a pass. --trials N runs N independent process pairs and requires
all N to pass (default 3).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib import error, request

DEFAULT_PROMPT = "Reply with exactly: OK"
DEFAULT_MAX_TOKENS = 16
DEFAULT_CTX_SIZE = 128
DEFAULT_TRIALS = 3
DEFAULT_TENSOR_SPLIT = "1,1,1"
DEFAULT_SEED = 0
DEFAULT_TEMPERATURE = 0.0

DEFAULT_MODEL_CANDIDATES = (
    "~/Ghostlink/models/stories15M-q4_0.gguf",
    "~/models/stories15M-q4_0.gguf",
)
LLAMA_CANDIDATES = (
    "~/.local/llama/src/build/bin/llama-server",
    "~/Ghostlink/bin/llama-server",
)
RPC_CANDIDATES = (
    "~/.local/llama/src/build/bin/ggml-rpc-server",
)

BAD_LOG_MARKERS = (
    "RPC handshake failed",
    "version mismatch",
    "Remote RPC server crashed",
)

LAYER_RE = re.compile(
    r"load_tensors:\s*layer\s+(\d+)\s+assigned to device\s+(RPC\d+)"
)
BUFFER_RE = re.compile(
    r"RPC\d+\[([^\]]+)\]\s+(model|KV)\s+buffer size\s*=\s*"
    r"([0-9.]+)\s*MiB",
    re.IGNORECASE,
)
COMMIT_RE = re.compile(r"commit\s+([0-9a-f]{7,40})")
BUILD_COMMIT_RE = re.compile(r"build\s+\d+\s+\(([0-9a-f]{7,40})\)")
RPC_VERSION_RE = re.compile(r"Starting RPC server v(\d+\.\d+\.\d+)")


def eprint(*args: object) -> None:
    print(*args, file=sys.stderr)


def free_port() -> int:
    sock = socket.socket()
    try:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])
    finally:
        sock.close()


def wait_port(port: int, timeout: float) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                return True
        except OSError:
            time.sleep(0.05)
    return False


def http_json(
    url: str, payload: dict[str, Any] | None = None, timeout: float = 5.0
) -> tuple[int, dict[str, Any]]:
    data = None if payload is None else json.dumps(payload).encode()
    req = request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json"} if data is not None else {},
        method="POST" if data is not None else "GET",
    )
    try:
        with request.urlopen(req, timeout=timeout) as resp:
            body = resp.read()
            return resp.status, json.loads(body)
    except error.HTTPError as exc:
        raw = exc.read().decode(errors="replace")
        try:
            parsed = json.loads(raw)
        except ValueError:
            parsed = {"raw": raw}
        return exc.code, parsed


def resolve_binary(explicit: str | None, candidates: tuple[str, ...]) -> Path | None:
    if explicit:
        path = Path(explicit).expanduser()
        return path if path.is_file() else None
    for candidate in candidates:
        path = Path(os.path.expanduser(candidate))
        if path.is_file():
            return path
    return None


def resolve_model(explicit: str | None) -> Path | None:
    if explicit:
        path = Path(explicit).expanduser()
        return path if path.is_file() else None
    for candidate in DEFAULT_MODEL_CANDIDATES:
        path = Path(os.path.expanduser(candidate))
        if path.is_file():
            return path
    return None


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def file_info(path: Path) -> dict[str, Any]:
    return {
        "path": str(path),
        "bytes": path.stat().st_size,
        "sha256": sha256_file(path),
    }


def normalize_ws(text: str) -> str:
    """Collapse every whitespace run to one space and strip the ends."""
    return " ".join(text.split())


def content_diff(left: str, right: str) -> dict[str, Any]:
    limit = min(len(left), len(right))
    offset = next((i for i in range(limit) if left[i] != right[i]), limit)
    return {
        "first_difference_offset": offset,
        "common_prefix_chars": offset,
        "left_chars": len(left),
        "right_chars": len(right),
        "left_repr": left[:400],
        "right_repr": right[:400],
        "whitespace_only": normalize_ws(left) == normalize_ws(right),
    }


def llama_server_version(path: Path) -> tuple[str, str | None]:
    proc = subprocess.run(
        [str(path), "--version"],
        capture_output=True,
        text=True,
        timeout=30,
    )
    text = (proc.stdout or "") + (proc.stderr or "")
    commit_match = COMMIT_RE.search(text)
    version_line = next(
        (line.strip() for line in text.splitlines() if line.startswith("version:")),
        text.splitlines()[0].strip() if text.splitlines() else "",
    )
    return version_line, (commit_match.group(1) if commit_match else None)


def coordinator_build_commit(log_text: str) -> str | None:
    match = BUILD_COMMIT_RE.search(log_text)
    return match.group(1) if match else None


def rpc_protocol_versions(log_text: str) -> list[str]:
    return RPC_VERSION_RE.findall(log_text)


def parse_split(
    log_text: str, rpc_ports: list[int]
) -> tuple[dict[str, list[int]], dict[tuple[str, str], float]]:
    """Parse layer assignments and buffer sizes from a verbose coordinator log.

    Mirrors the Phase 2.1 harness check so the parity test requires the same
    evidence that a real split happened.
    """
    layers: dict[str, list[int]] = {}
    for match in LAYER_RE.finditer(log_text):
        layers.setdefault(match.group(2), []).append(int(match.group(1)))
    layers = {dev: sorted(set(nums)) for dev, nums in layers.items()}

    port_to_dev = {str(port): f"RPC{i}" for i, port in enumerate(rpc_ports)}
    buffers: dict[tuple[str, str], float] = {}
    for match in BUFFER_RE.finditer(log_text):
        address = match.group(1)
        port = address.rsplit(":", 1)[-1]
        dev = port_to_dev.get(port, match.group(0).split("[")[0])
        key = (dev, match.group(2).lower())
        buffers[key] = max(buffers.get(key, 0.0), float(match.group(3)))

    return layers, buffers


def wait_ready(base: str, timeout: float) -> str:
    """Return the model id advertised by /v1/models once the server is loaded."""
    deadline = time.monotonic() + timeout
    last_err: Exception | None = None
    while time.monotonic() < deadline:
        try:
            status, body = http_json(f"{base}/v1/models", timeout=1.0)
            if status == 200:
                models = body.get("data") or []
                if models:
                    model_id = str(models[0].get("id") or "")
                    if model_id:
                        return model_id
        except Exception as exc:  # noqa: BLE001 - retry until timeout
            last_err = exc
        time.sleep(0.2)
    raise RuntimeError(f"server did not expose /v1/models with a model id: {last_err}")


def chat_completion(base: str, model_id: str, cfg: "Config") -> dict[str, Any]:
    payload = {
        "model": model_id,
        "messages": [{"role": "user", "content": cfg.prompt}],
        "max_tokens": cfg.max_tokens,
        "temperature": cfg.temperature,
    }
    status, body = http_json(
        f"{base}/v1/chat/completions",
        payload,
        timeout=min(60.0, max(10.0, cfg.timeout / 3)),
    )
    if status != 200:
        raise RuntimeError(
            f"chat completion returned HTTP {status}: {json.dumps(body)[:400]}"
        )
    choices = body.get("choices") or [{}]
    message = choices[0].get("message") or {}
    content = message.get("content")
    if not isinstance(content, str) or not content.strip():
        raise RuntimeError(f"chat completion returned empty content: {json.dumps(body)[:400]}")
    return body


def stop_process(proc: subprocess.Popen, timeout: float = 3.0) -> None:
    if proc.poll() is not None:
        return
    proc.terminate()
    try:
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=timeout)


def log_tail(path: Path, lines: int = 40) -> str:
    try:
        text = path.read_text(errors="replace")
    except OSError:
        return f"<unreadable log: {path}>"
    return "\n".join(text.splitlines()[-lines:])


@dataclass
class Config:
    model: Path
    llama: Path
    rpc: Path
    prompt: str
    max_tokens: int
    ctx_size: int
    tensor_split: str
    seed: int
    temperature: float
    timeout: float
    trials: int
    normalize_whitespace: bool


@dataclass
class Run:
    label: str
    mode: str  # "split" or "single"
    base: str
    model_id: str
    response_model: str
    content: str
    usage: dict[str, Any]
    fingerprint: str | None
    finish_reason: str
    log_path: Path
    layers: dict[str, list[int]] = field(default_factory=dict)
    buffers: dict[tuple[str, str], float] = field(default_factory=dict)
    rpc_protocol_versions: list[str] = field(default_factory=list)
    coordinator_commit: str | None = None

    @property
    def split_used_rpc(self) -> bool:
        if self.mode != "split":
            return False
        required = {f"RPC{i}" for i in range(2)}
        if not required.issubset(self.layers):
            return False
        if any(not self.layers.get(dev) for dev in required):
            return False
        for dev in required:
            for kind in ("model", "kv"):
                if self.buffers.get((dev, kind), 0.0) <= 0.0:
                    return False
        return True

    def summary(self) -> str:
        parts: list[str] = []
        if self.layers:
            parts.append(
                "layers "
                + " ".join(f"{dev}={len(self.layers[dev])}" for dev in sorted(self.layers))
            )
        if self.buffers:
            parts.append(
                "buffers "
                + ", ".join(
                    f"{dev}-{kind}={size:.2f}MiB"
                    for (dev, kind), size in sorted(self.buffers.items())
                )
            )
        if not self.layers:
            parts.append("local (no RPC)")
        parts.append(f"content={self.content!r}")
        parts.append(f"usage={json.dumps(self.usage, sort_keys=True)}")
        parts.append(f"finish={self.finish_reason}")
        return " | ".join(parts)


def split_command(cfg: Config, coord_port: int, rpc_ports: list[int]) -> list[str]:
    return [
        str(cfg.llama),
        "-m",
        str(cfg.model),
        "--rpc",
        ",".join(f"127.0.0.1:{port}" for port in rpc_ports),
        "--tensor-split",
        cfg.tensor_split,
        "--host",
        "127.0.0.1",
        "--port",
        str(coord_port),
        "--ctx-size",
        str(cfg.ctx_size),
        "--seed",
        str(cfg.seed),
        "--verbose",
    ]


def single_command(cfg: Config, port: int) -> list[str]:
    return [
        str(cfg.llama),
        "-m",
        str(cfg.model),
        "--host",
        "127.0.0.1",
        "--port",
        str(port),
        "--ctx-size",
        str(cfg.ctx_size),
        "--seed",
        str(cfg.seed),
        "--verbose",
    ]


def run_split(cfg: Config, work: Path, trial: int) -> Run:
    rpc_ports = [free_port() for _ in range(2)]
    coord_port = free_port()
    base = f"http://127.0.0.1:{coord_port}"
    coord_log = work / f"trial{trial}-coord.log"
    rpc_logs = [work / f"trial{trial}-rpc-{index}.log" for index in (1, 2)]

    procs: list[subprocess.Popen] = []
    files: list[Any] = []
    try:
        for index, (port, log_path) in enumerate(zip(rpc_ports, rpc_logs), 1):
            log_file = log_path.open("wb")
            files.append(log_file)
            procs.append(
                subprocess.Popen(
                    [str(cfg.rpc), "-H", "127.0.0.1", "-p", str(port)],
                    stdout=log_file,
                    stderr=subprocess.STDOUT,
                )
            )
        for index, port in enumerate(rpc_ports, 1):
            if not wait_port(port, timeout=5.0):
                raise RuntimeError(f"RPC worker {index} did not listen on port {port}")

        coord_file = coord_log.open("wb")
        files.append(coord_file)
        procs.append(
            subprocess.Popen(
                split_command(cfg, coord_port, rpc_ports),
                stdout=coord_file,
                stderr=subprocess.STDOUT,
            )
        )

        model_id = wait_ready(base, cfg.timeout)
        body = chat_completion(base, model_id, cfg)
        time.sleep(0.2)  # let the verbose coordinator flush before parsing

        log_text = coord_log.read_text(errors="replace")
        if any(marker in log_text for marker in BAD_LOG_MARKERS):
            raise RuntimeError("coordinator log contains an RPC handshake/version error")
        layers, buffers = parse_split(log_text, rpc_ports)
        versions = rpc_protocol_versions("".join(path.read_text(errors="replace") for path in rpc_logs))

        choices = body.get("choices") or [{}]
        message = choices[0].get("message") or {}
        return Run(
            label="split",
            mode="split",
            base=base,
            model_id=model_id,
            response_model=str(body.get("model") or ""),
            content=message.get("content", ""),
            usage=body.get("usage") or {},
            fingerprint=body.get("system_fingerprint"),
            finish_reason=str(choices[0].get("finish_reason") or ""),
            log_path=coord_log,
            layers=layers,
            buffers=buffers,
            rpc_protocol_versions=versions,
            coordinator_commit=coordinator_build_commit(log_text),
        )
    finally:
        for proc in reversed(procs):
            stop_process(proc)
        for log_file in files:
            try:
                log_file.close()
            except Exception:  # noqa: BLE001
                pass


def run_single(cfg: Config, work: Path, trial: int) -> Run:
    port = free_port()
    base = f"http://127.0.0.1:{port}"
    log_path = work / f"trial{trial}-single.log"
    log_file = log_path.open("wb")
    proc: subprocess.Popen | None = None
    try:
        proc = subprocess.Popen(
            single_command(cfg, port),
            stdout=log_file,
            stderr=subprocess.STDOUT,
        )
        model_id = wait_ready(base, cfg.timeout)
        body = chat_completion(base, model_id, cfg)
        time.sleep(0.2)
        log_text = log_path.read_text(errors="replace")
        choices = body.get("choices") or [{}]
        message = choices[0].get("message") or {}
        return Run(
            label="single",
            mode="single",
            base=base,
            model_id=model_id,
            response_model=str(body.get("model") or ""),
            content=message.get("content", ""),
            usage=body.get("usage") or {},
            fingerprint=body.get("system_fingerprint"),
            finish_reason=str(choices[0].get("finish_reason") or ""),
            log_path=log_path,
        )
    finally:
        if proc is not None:
            stop_process(proc)
        try:
            log_file.close()
        except Exception:  # noqa: BLE001
            pass


def compare_runs(
    split: Run,
    single: Run,
    *,
    llama_commit: str | None,
    normalize_whitespace: bool,
) -> dict[str, Any]:
    reasons: list[str] = []
    checks: dict[str, Any] = {}

    model_id_ok = split.model_id == single.model_id
    checks["model_id"] = {"ok": model_id_ok, "split": split.model_id, "single": single.model_id}
    if not model_id_ok:
        reasons.append(f"model id differs: split={split.model_id!r} single={single.model_id!r}")

    response_model_ok = split.response_model == single.response_model
    checks["response_model_echo"] = {
        "ok": response_model_ok,
        "split": split.response_model,
        "single": single.response_model,
    }
    if not response_model_ok:
        reasons.append(
            "response model echo differs: "
            f"split={split.response_model!r} single={single.response_model!r}"
        )

    content_exact = split.content == single.content
    content_normalized = normalize_ws(split.content) == normalize_ws(single.content)
    content_ok = content_exact or (normalize_whitespace and content_normalized)
    content_check: dict[str, Any] = {
        "ok": content_ok,
        "exact": content_exact,
        "normalized": content_normalized,
        "allow_whitespace": normalize_whitespace,
    }
    if not content_ok:
        if content_normalized:
            reasons.append(
                "content differs only by whitespace and --normalize-whitespace was not set"
            )
        else:
            reasons.append("content differs")
            content_check["diff"] = content_diff(split.content, single.content)
    checks["content"] = content_check

    usage_ok = split.usage == single.usage
    checks["usage"] = {"ok": usage_ok, "split": split.usage, "single": single.usage}
    if not usage_ok:
        reasons.append(
            "usage differs: "
            f"split={json.dumps(split.usage, sort_keys=True)} "
            f"single={json.dumps(single.usage, sort_keys=True)}"
        )

    split_rpc_ok = split.split_used_rpc
    checks["split_used_rpc"] = {
        "ok": split_rpc_ok,
        "layers": {dev: nums for dev, nums in sorted(split.layers.items())},
        "buffers_mib": {
            f"{dev}-{kind}": size
            for (dev, kind), size in sorted(split.buffers.items())
        },
    }
    if not split_rpc_ok:
        reasons.append(
            "split leg did not use both RPC workers (layer assignment or model/KV buffer evidence missing)"
        )

    build_ok = bool(
        split.rpc_protocol_versions
        and len(set(split.rpc_protocol_versions)) == 1
        and split.coordinator_commit
        and split.coordinator_commit == llama_commit
    )
    checks["same_build"] = {
        "ok": build_ok,
        "coordinator_commit": split.coordinator_commit,
        "llama_server_commit": llama_commit,
        "rpc_protocol_versions": split.rpc_protocol_versions,
    }
    if not build_ok:
        reasons.append(
            "same-build assertion failed: coordinator build commit, RPC protocol version, "
            "or llama-server --version commit did not match"
        )

    return {"ok": not reasons, "reasons": reasons, "checks": checks}


def print_trial(index: int, total: int, split: Run, single: Run, comparison: dict[str, Any]) -> None:
    print(f"trial {index}/{total}")
    print(f"  split  : {split.summary()}")
    print(f"  single : {single.summary()}")
    checks = comparison["checks"]
    content_check = checks["content"]
    if content_check["ok"] and content_check["exact"]:
        content_state = "content=OK(exact)"
    elif content_check["ok"]:
        content_state = "content=OK(normalized-only; exact=False)"
    else:
        content_state = "content=FAIL"
    print(
        "  checks : "
        f"{'model_id=OK' if checks['model_id']['ok'] else 'model_id=FAIL'} | "
        f"{content_state} | "
        f"{'usage=OK' if checks['usage']['ok'] else 'usage=FAIL'} | "
        f"{'split_rpc=OK' if checks['split_used_rpc']['ok'] else 'split_rpc=FAIL'} | "
        f"{'same_build=OK' if checks['same_build']['ok'] else 'same_build=FAIL'}"
    )
    if comparison["reasons"]:
        print("  reasons:")
        for reason in comparison["reasons"]:
            print(f"    - {reason}")
    diff = content_check.get("diff")
    if diff:
        print(
            "  diff   : first difference at char offset "
            f"{diff['first_difference_offset']} "
            f"(common prefix {diff['common_prefix_chars']})"
        )
        print(f"           split  ({diff['left_chars']} chars): {diff['left_repr']!r}")
        print(f"           single ({diff['right_chars']} chars): {diff['right_repr']!r}")
        if diff["whitespace_only"]:
            print("           note: the difference is whitespace-only")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=__doc__.split("\n\n")[0],
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--model", help="path to a small GGUF (default: example stories15M)")
    parser.add_argument("--llama-server", help="path to llama-server (same build as RPC server)")
    parser.add_argument("--rpc-server", help="path to ggml-rpc-server (same build as llama-server)")
    parser.add_argument("--prompt", default=DEFAULT_PROMPT, help="prompt for both sides")
    parser.add_argument("--max-tokens", type=int, default=DEFAULT_MAX_TOKENS, help="max generated tokens for both sides (default: 16)")
    parser.add_argument("--ctx-size", type=int, default=DEFAULT_CTX_SIZE, help="context size for both servers (default: 128)")
    parser.add_argument(
        "--tensor-split",
        default=DEFAULT_TENSOR_SPLIT,
        help="coordinator,worker0,worker1 layer fractions (default: 1,1,1)",
    )
    parser.add_argument("--trials", type=int, default=DEFAULT_TRIALS, help="independent process pairs (default: 3)")
    parser.add_argument("--temperature", type=float, default=DEFAULT_TEMPERATURE, help="must be 0 (greedy)")
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED, help="RNG seed passed to both servers (default: 0)")
    parser.add_argument("--timeout", type=float, default=120.0, help="server startup timeout in seconds")
    parser.add_argument(
        "--normalize-whitespace",
        action="store_true",
        help="allow whitespace-only content differences (reported as normalized-only)",
    )
    parser.add_argument("--keep-logs", action="store_true", help="keep logs on success/failure")
    parser.add_argument("--json-out", help="write a JSON record of the run to this path")
    parser.add_argument("--dry-run", action="store_true", help="print resolved paths and commands, exit")
    args = parser.parse_args(argv)

    if args.trials < 1:
        parser.error("--trials must be >= 1")
    if args.max_tokens < 1:
        parser.error("--max-tokens must be >= 1")
    if args.ctx_size < 1:
        parser.error("--ctx-size must be >= 1")
    if args.temperature != 0:
        parser.error("this parity criterion is defined for temperature 0 (greedy); got %r" % args.temperature)
    split_values = [part for part in args.tensor_split.split(",") if part]
    if len(split_values) != 3:
        parser.error("--tensor-split needs 3 values for local + 2 workers (default: 1,1,1)")
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    model = resolve_model(args.model)
    llama = resolve_binary(args.llama_server, LLAMA_CANDIDATES)
    rpc = resolve_binary(args.rpc_server, RPC_CANDIDATES)
    if model is None or llama is None or rpc is None:
        eprint("missing required tool/model")
        if model is None:
            eprint(f"  model: pass --model or place a GGUF at one of: {DEFAULT_MODEL_CANDIDATES}")
        if llama is None:
            eprint(f"  llama-server: pass --llama-server or add one of: {LLAMA_CANDIDATES}")
        if rpc is None:
            eprint(f"  ggml-rpc-server: pass --rpc-server or add one of: {RPC_CANDIDATES}")
        if llama is None or rpc is None:
            eprint("llama-server and ggml-rpc-server must come from the same llama.cpp build")
        return 2

    cfg = Config(
        model=model,
        llama=llama,
        rpc=rpc,
        prompt=args.prompt,
        max_tokens=args.max_tokens,
        ctx_size=args.ctx_size,
        tensor_split=args.tensor_split,
        seed=args.seed,
        temperature=args.temperature,
        timeout=args.timeout,
        trials=args.trials,
        normalize_whitespace=args.normalize_whitespace,
    )

    if args.dry_run:
        rpc_ports = [free_port() for _ in range(2)]
        coord_port = free_port()
        single_port = free_port()
        print("model:", model)
        print("llama-server:", llama)
        print("ggml-rpc-server:", rpc)
        print("split coordinator:", f"http://127.0.0.1:{coord_port}")
        print("split rpc workers:", ", ".join(f"127.0.0.1:{port}" for port in rpc_ports))
        print("split command:", split_command(cfg, coord_port, rpc_ports))
        print("single command:", single_command(cfg, single_port))
        print(f"trials: {cfg.trials}  prompt: {cfg.prompt!r}  max_tokens: {cfg.max_tokens}  "
              f"temperature: {cfg.temperature}  seed: {cfg.seed}  ctx_size: {cfg.ctx_size}  "
              f"tensor_split: {cfg.tensor_split}")
        return 0

    llama_version_line, llama_commit = llama_server_version(llama)
    work = Path(tempfile.mkdtemp(prefix="mf-parity-"))
    trials: list[dict[str, Any]] = []
    matched = 0
    infra_error = ""
    parity_failed = False
    keep_logs = args.keep_logs
    model_info = file_info(model)
    llama_info = file_info(llama)
    rpc_info = file_info(rpc)

    print("Phase 2.4 parity: single-node vs two-worker RPC split")
    print(f"  model            : {model} ({model_info['bytes']} bytes, sha256 {model_info['sha256'][:16]}...)")
    print(f"  llama-server     : {llama} ({llama_info['bytes']} bytes, sha256 {llama_info['sha256'][:16]}...)")
    print(f"  ggml-rpc-server  : {rpc} ({rpc_info['bytes']} bytes, sha256 {rpc_info['sha256'][:16]}...)")
    print(f"  llama-server --version: {llama_version_line}")
    print(f"  workload         : prompt={cfg.prompt!r} max_tokens={cfg.max_tokens} "
          f"temperature={cfg.temperature} seed={cfg.seed} ctx_size={cfg.ctx_size} "
          f"tensor_split={cfg.tensor_split} trials={cfg.trials}")
    print("  criterion        : per trial, HTTP 200 + non-empty content + genuine RPC split "
          "(layers on RPC0/RPC1, non-zero buffers, clean handshake) + same build "
          f"+ equal model id + content {'exact' if not cfg.normalize_whitespace else 'exact or whitespace-normalized'} "
          "+ equal usage; all trials must pass")

    try:
        for index in range(1, cfg.trials + 1):
            try:
                split = run_split(cfg, work, index)
                single = run_single(cfg, work, index)
            except Exception as exc:  # noqa: BLE001 - CLI boundary
                infra_error = f"trial {index}: infrastructure failure: {exc}"
                keep_logs = True
                eprint(f"FAIL: {infra_error}")
                for log_path in sorted(work.glob(f"trial{index}-*.log")):
                    eprint(f"--- {log_path.name} (tail) ---")
                    eprint(log_tail(log_path))
                break

            comparison = compare_runs(
                split,
                single,
                llama_commit=llama_commit,
                normalize_whitespace=cfg.normalize_whitespace,
            )
            trials.append(
                {
                    "index": index,
                    "ok": comparison["ok"],
                    "split": {
                        "base": split.base,
                        "model_id": split.model_id,
                        "response_model": split.response_model,
                        "content": split.content,
                        "usage": split.usage,
                        "fingerprint": split.fingerprint,
                        "finish_reason": split.finish_reason,
                        "layers": split.layers,
                        "buffers_mib": {
                            f"{dev}-{kind}": size
                            for (dev, kind), size in sorted(split.buffers.items())
                        },
                        "rpc_protocol_versions": split.rpc_protocol_versions,
                        "coordinator_commit": split.coordinator_commit,
                        "log": str(split.log_path),
                    },
                    "single": {
                        "base": single.base,
                        "model_id": single.model_id,
                        "response_model": single.response_model,
                        "content": single.content,
                        "usage": single.usage,
                        "fingerprint": single.fingerprint,
                        "finish_reason": single.finish_reason,
                        "log": str(single.log_path),
                    },
                    "comparison": comparison,
                }
            )
            print_trial(index, cfg.trials, split, single, comparison)
            if comparison["ok"]:
                matched += 1
            elif not comparison["checks"]["split_used_rpc"]["ok"] or not comparison["checks"]["same_build"]["ok"]:
                infra_error = f"trial {index}: invalid parity run: " + "; ".join(comparison["reasons"])
                keep_logs = True
                eprint(f"FAIL: {infra_error}")
                for log_path in sorted(work.glob(f"trial{index}-*.log")):
                    eprint(f"--- {log_path.name} (tail) ---")
                    eprint(log_tail(log_path))
                break
            else:
                parity_failed = True
                keep_logs = True
    finally:
        if keep_logs or sys.exc_info()[0] is not None:
            print(f"logs: {work}")
        else:
            shutil.rmtree(work, ignore_errors=True)

    if infra_error:
        eprint(f"RESULT: FAIL (infrastructure, exit 3) — {infra_error}")
        exit_code = 3
    elif parity_failed:
        eprint(
            f"RESULT: FAIL (parity, exit 4) — {matched}/{cfg.trials} trials matched; "
            "at least one trial differed in model id, content, or usage after a valid run. "
            "Measured differences are printed above; do not widen the criterion or retry to force a pass."
        )
        exit_code = 4
    else:
        print(
            f"RESULT: PASS — {matched}/{cfg.trials} trials matched "
            "(model id, content exact" 
            + (" or whitespace-normalized" if cfg.normalize_whitespace else "")
            + ", usage, genuine two-worker RPC split, same build)"
        )
        exit_code = 0

    record = {
        "test": "phase2.4-single-node-parity",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "params": {
            "prompt": cfg.prompt,
            "max_tokens": cfg.max_tokens,
            "temperature": cfg.temperature,
            "seed": cfg.seed,
            "ctx_size": cfg.ctx_size,
            "tensor_split": cfg.tensor_split,
            "trials": cfg.trials,
            "normalize_whitespace": cfg.normalize_whitespace,
        },
        "artifacts": {
            "model": model_info,
            "llama_server": llama_info,
            "rpc_server": rpc_info,
        },
        "build": {
            "llama_server_version": llama_version_line,
            "llama_server_commit": llama_commit,
        },
        "criterion": {
            "content": "exact by default; --normalize-whitespace permits whitespace-only differences",
            "usage": "exact object equality",
            "model_id": "exact string equality of the /v1/models id and response echo",
            "trials_required": cfg.trials,
            "all_trials_must_pass": True,
        },
        "trials": trials,
        "verdict": "PASS" if exit_code == 0 else "FAIL",
        "exit_code": exit_code,
        "infra_error": infra_error or None,
        "logs_dir": str(work) if keep_logs or sys.exc_info()[0] is not None else None,
    }
    if args.json_out:
        try:
            Path(args.json_out).parent.mkdir(parents=True, exist_ok=True)
            Path(args.json_out).write_text(json.dumps(record, indent=2, sort_keys=False) + "\n")
        except OSError as exc:
            eprint(f"warning: could not write --json-out {args.json_out}: {exc}")
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
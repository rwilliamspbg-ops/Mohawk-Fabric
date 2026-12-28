#!/usr/bin/env python3
"""Thin HF Transformers + PEFT trainer for the Phase 3 FL Beta single-tensor LoRA.

This is a thin adapter over an existing fine-tuning runtime, not new training
math: it loads an HF Llama base, wraps it with PEFT LoRA targeting
``model.layers.0.self_attn.q_proj`` (r=4, alpha=8), loads the shared ``A`` into
``lora_A``, freezes ``A``, and trains only ``lora_B`` with a standard
``transformers.Trainer`` run (AdamW + causal-LM cross-entropy) on local JSONL
text.  Nothing is sent anywhere: the only artifact that leaves the client is
``update.json`` with exactly ``client_id``, ``vector`` (flat ``B`` row-major,
16*4 = 64 floats) and ``digest`` (SHA-256 over little-endian float64 bytes).

Example (see docs/PHASE3_FL_REAL_CONTRACT.md §3)::

    python3 scripts/fl_runtime_trainer.py \
      --base tests/fixtures/fl-tiny-llama/hf \
      --data client.jsonl \
      --adapter-a A.json \
      --adapter-shape '{"a":[4,16],"b":[16,4]}' \
      --client-id c1 \
      --out client1 \
      --steps 80 --lr 0.02 --seed 1

``--out`` contains ``update.json`` (the submission), an optional PEFT adapter
directory for debugging (``adapter/``, never submitted), and ``run-meta.json``
(non-data provenance: hashes of the inputs and the run configuration).
The client's local JSONL stays local.

Exit codes: 0 success, 2 usage error, 1 any load/shape/training/finite error.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import struct
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Sequence

# --------------------------------------------------------------------------
# Contract constants.
# --------------------------------------------------------------------------

TARGET_MODULE = "model.layers.0.self_attn.q_proj"
RANK = 4
ALPHA = 8
A_SHAPE = (4, 16)
B_SHAPE = (16, 4)
UPDATE_KEYS = ("client_id", "vector", "digest")
DATA_KEYS = frozenset(
    {
        "data",
        "dataset",
        "local_data",
        "local_dataset",
        "samples",
        "examples",
        "features",
        "labels",
        "label",
        "train",
        "holdout",
        "x",
        "y",
        "inputs",
        "targets",
        "text",
        "messages",
        "content",
    }
)
#: ``text``/``messages``/``content`` are allowed *inside* each JSONL line, never
#: inside update.json; the set above is used by the payload guard below.
UPDATE_FORBIDDEN_KEYS = DATA_KEYS - {"text", "messages", "content"}

DEFAULT_STEPS = 200
DEFAULT_LR = 0.02
DEFAULT_SEED = 0
DEFAULT_BATCH_SIZE = 4
DEFAULT_MAX_LENGTH = 256


# --------------------------------------------------------------------------
# Digests (contract: sha256 over little-endian float64 bytes, 8 per element).
# --------------------------------------------------------------------------


def vector_bytes(vector: Iterable[float]) -> bytes:
    values = [float(v) for v in vector]
    if not values:
        raise ValueError("vector must not be empty")
    if not all(math.isfinite(v) for v in values):
        raise ValueError("vector contains a non-finite value")
    return b"".join(struct.pack("<d", v) for v in values)


def update_digest(vector: Iterable[float]) -> str:
    return "sha256:" + hashlib.sha256(vector_bytes(vector)).hexdigest()


# --------------------------------------------------------------------------
# Adapter-A loading and shape validation.
# --------------------------------------------------------------------------


def load_adapter_a(path: Path, expected_shape: tuple[int, int]) -> list[list[float]]:
    """Load the shared A matrix from JSON.

    Accepts either the documented nested form (``{"shape": [r, in], "a": [[...]]}``)
    or a bare nested list.  Returns rows of ``expected_shape``.
    """
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise RuntimeError(f"cannot read adapter A {path}: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"adapter A {path} is not valid JSON: {exc}") from exc

    matrix: Any = raw.get("a") if isinstance(raw, dict) and "a" in raw else raw
    if not isinstance(matrix, list) or not matrix:
        raise RuntimeError(f"adapter A {path}: expected a nested list, got {type(matrix).__name__}")
    rows: list[list[float]] = []
    for row_index, row in enumerate(matrix):
        if not isinstance(row, list):
            raise RuntimeError(f"adapter A {path}: row {row_index} is not a list")
        values: list[float] = []
        for col_index, value in enumerate(row):
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise RuntimeError(
                    f"adapter A {path}: [{row_index}][{col_index}] is not a number: {value!r}"
                )
            number = float(value)
            if not math.isfinite(number):
                raise RuntimeError(f"adapter A {path}: [{row_index}][{col_index}] is not finite")
            values.append(number)
        rows.append(values)

    if not rows:
        raise RuntimeError(f"adapter A {path}: empty matrix")
    width = len(rows[0])
    if any(len(row) != width for row in rows):
        raise RuntimeError(f"adapter A {path}: ragged rows (expected {width} columns)")
    if (len(rows), width) != expected_shape:
        raise RuntimeError(
            f"adapter A {path}: shape {(len(rows), width)} != expected {expected_shape}"
        )
    return rows


def parse_adapter_shape(text: str) -> dict[str, tuple[int, int]]:
    try:
        raw = json.loads(text)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"--adapter-shape is not valid JSON: {exc}") from exc
    if not isinstance(raw, dict):
        raise RuntimeError("--adapter-shape must be a JSON object with 'a' and 'b'")
    try:
        a_shape = tuple(int(v) for v in raw["a"])
        b_shape = tuple(int(v) for v in raw["b"])
    except (KeyError, TypeError, ValueError) as exc:
        raise RuntimeError(f"--adapter-shape must contain integer 'a' and 'b' shapes: {exc}") from exc
    if len(a_shape) != 2 or len(b_shape) != 2:
        raise RuntimeError("--adapter-shape 'a' and 'b' must be 2-D shapes")
    if a_shape != A_SHAPE or b_shape != B_SHAPE:
        raise RuntimeError(
            f"--adapter-shape must be exactly a={list(A_SHAPE)} b={list(B_SHAPE)} "
            f"(got a={list(a_shape)} b={list(b_shape)})"
        )
    return {"a": a_shape, "b": b_shape}


# --------------------------------------------------------------------------
# Local JSONL text.
# --------------------------------------------------------------------------


def read_jsonl_texts(path: Path) -> list[str]:
    """Read local JSONL text; each line must be an object with a string 'text'.

    The file never leaves the client; only the flat B update is returned.
    """
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        raise RuntimeError(f"cannot read local data {path}: {exc}") from exc
    texts: list[str] = []
    for line_number, line in enumerate(lines, start=1):
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError as exc:
            raise RuntimeError(f"{path}:{line_number}: invalid JSON: {exc}") from exc
        if not isinstance(record, dict):
            raise RuntimeError(f"{path}:{line_number}: expected a JSON object")
        text = record.get("text")
        if not isinstance(text, str):
            raise RuntimeError(f"{path}:{line_number}: missing string field 'text'")
        texts.append(text)
    if not texts:
        raise RuntimeError(f"{path}: no training examples")
    return texts


# --------------------------------------------------------------------------
# Dataset / collator (text-only causal language modeling).
# --------------------------------------------------------------------------


class TextDataset:
    def __init__(self, texts: Sequence[str], tokenizer: Any, max_length: int) -> None:
        self.texts = list(texts)
        self.tokenizer = tokenizer
        self.max_length = int(max_length)

    def __len__(self) -> int:
        return len(self.texts)

    def __getitem__(self, index: int) -> dict[str, list[int]]:
        encoded = self.tokenizer(
            self.texts[index],
            max_length=self.max_length,
            truncation=True,
            padding=False,
            return_attention_mask=True,
        )
        input_ids = list(encoded["input_ids"])
        attention_mask = list(encoded["attention_mask"])
        return {"input_ids": input_ids, "attention_mask": attention_mask, "labels": list(input_ids)}


class DataCollator:
    """Right-pad a batch; labels are masked with -100 on padding."""

    def __init__(self, pad_token_id: int) -> None:
        self.pad_token_id = int(pad_token_id)

    def __call__(self, features: Sequence[dict[str, list[int]]]) -> dict[str, "torch.Tensor"]:
        import torch

        max_length = max(len(feature["input_ids"]) for feature in features)
        input_ids: list[list[int]] = []
        attention_mask: list[list[int]] = []
        labels: list[list[int]] = []
        for feature in features:
            length = len(feature["input_ids"])
            pad = max_length - length
            input_ids.append(list(feature["input_ids"]) + [self.pad_token_id] * pad)
            attention_mask.append(list(feature["attention_mask"]) + [0] * pad)
            labels.append(list(feature["labels"]) + [-100] * pad)
        return {
            "input_ids": torch.tensor(input_ids, dtype=torch.long),
            "attention_mask": torch.tensor(attention_mask, dtype=torch.long),
            "labels": torch.tensor(labels, dtype=torch.long),
        }


# --------------------------------------------------------------------------
# PEFT plumbing.
# --------------------------------------------------------------------------


def build_peft_model(base: Path, adapter_a: Sequence[Sequence[float]]):
    """Load the HF base, wrap it with LoRA on the target projection, load A, freeze A.

    Returns ``(peft_model, tokenizer, lora_a_weight, lora_b_weight)`` where the
    weights are the live PEFT tensors (lora_A frozen, lora_B trainable).
    """
    import torch
    from peft import LoraConfig, get_peft_model
    from transformers import AutoModelForCausalLM, AutoTokenizer

    tokenizer = AutoTokenizer.from_pretrained(str(base), local_files_only=True)
    if tokenizer.pad_token is None:
        tokenizer.pad_token = tokenizer.eos_token

    model = AutoModelForCausalLM.from_pretrained(
        str(base), local_files_only=True, dtype="float32"
    )
    model.config.use_cache = False

    lora_config = LoraConfig(
        r=RANK,
        lora_alpha=ALPHA,
        target_modules=[TARGET_MODULE],
        lora_dropout=0.0,
        bias="none",
        task_type="CAUSAL_LM",
    )
    peft_model = get_peft_model(model, lora_config)

    target = None
    for name, module in peft_model.named_modules():
        if name.endswith(TARGET_MODULE) and hasattr(module, "lora_A"):
            target = module
            break
    if target is None:
        raise RuntimeError(f"could not locate LoRA module for {TARGET_MODULE}")

    lora_a = target.lora_A["default"].weight  # shape [r, in] = [4, 16]
    lora_b = target.lora_B["default"].weight  # shape [out, r] = [16, 4]
    if tuple(lora_a.shape) != A_SHAPE:
        raise RuntimeError(f"lora_A shape {tuple(lora_a.shape)} != {A_SHAPE}")
    if tuple(lora_b.shape) != B_SHAPE:
        raise RuntimeError(f"lora_B shape {tuple(lora_b.shape)} != {B_SHAPE}")

    with torch.no_grad():
        lora_a.copy_(torch.tensor(adapter_a, dtype=lora_a.dtype, device=lora_a.device))

    # Freeze A (and everything else); train B only.
    for name, parameter in peft_model.named_parameters():
        if "lora_A" in name:
            parameter.requires_grad_(False)
        elif "lora_B" in name:
            parameter.requires_grad_(True)
        else:
            parameter.requires_grad_(False)

    trainable = [p for p in peft_model.parameters() if p.requires_grad]
    trainable_elements = sum(p.numel() for p in trainable)
    if trainable_elements != B_SHAPE[0] * B_SHAPE[1]:
        raise RuntimeError(
            f"expected only the {B_SHAPE[0] * B_SHAPE[1]} B elements to be trainable, "
            f"found {trainable_elements}"
        )
    return peft_model, tokenizer, lora_a, lora_b


# --------------------------------------------------------------------------
# Training and update writing.
# --------------------------------------------------------------------------


@dataclass
class TrainerConfig:
    base: Path
    data: Path
    adapter_a: Path
    client_id: str
    out: Path
    steps: int
    lr: float
    seed: int
    batch_size: int
    max_length: int
    save_adapter: bool


def train_update(config: TrainerConfig) -> tuple[list[float], str, dict[str, Any]]:
    import torch
    from transformers import Trainer, TrainingArguments

    torch.manual_seed(config.seed)
    torch.use_deterministic_algorithms(True, warn_only=True)

    adapter_a = load_adapter_a(config.adapter_a, A_SHAPE)
    peft_model, tokenizer, _lora_a, lora_b = build_peft_model(config.base, adapter_a)
    texts = read_jsonl_texts(config.data)

    dataset = TextDataset(texts, tokenizer, config.max_length)
    collator = DataCollator(tokenizer.pad_token_id)

    output_dir = config.out / "trainer-state"
    arguments = TrainingArguments(
        output_dir=str(output_dir),
        max_steps=int(config.steps),
        learning_rate=float(config.lr),
        per_device_train_batch_size=int(config.batch_size),
        warmup_steps=0,
        lr_scheduler_type="constant",
        logging_steps=max(1, int(config.steps) // 10),
        save_strategy="no",
        report_to=[],
        seed=int(config.seed),
        data_seed=int(config.seed),
        remove_unused_columns=False,
        dataloader_num_workers=0,
        dataloader_pin_memory=False,
        disable_tqdm=True,
        optim="adamw_torch",
        bf16=False,
        fp16=False,
        tf32=False,
    )
    trainer = Trainer(
        model=peft_model,
        args=arguments,
        train_dataset=dataset,
        data_collator=collator,
    )
    trainer.train()

    if config.save_adapter:
        save_client_adapter(peft_model, config.out)

    vector = [float(value) for value in lora_b.detach().float().cpu().reshape(-1).tolist()]
    if len(vector) != B_SHAPE[0] * B_SHAPE[1]:
        raise RuntimeError(f"trained B has length {len(vector)}, expected {B_SHAPE[0] * B_SHAPE[1]}")
    if not all(math.isfinite(value) for value in vector):
        raise RuntimeError("trained B contains a non-finite value")
    digest = update_digest(vector)

    meta = {
        "client_id": config.client_id,
        "target_module": TARGET_MODULE,
        "rank": RANK,
        "alpha": ALPHA,
        "adapter_a_shape": list(A_SHAPE),
        "adapter_b_shape": list(B_SHAPE),
        "steps": int(config.steps),
        "lr": float(config.lr),
        "seed": int(config.seed),
        "batch_size": int(config.batch_size),
        "max_length": int(config.max_length),
        "examples": len(texts),
        "data_sha256": hashlib.sha256(config.data.read_bytes()).hexdigest(),
        "adapter_a_sha256": hashlib.sha256(
            json.dumps(adapter_a, separators=(",", ":"), sort_keys=True).encode()
        ).hexdigest(),
        "vector_length": len(vector),
        "vector_digest": digest,
        "trainable_parameters": int(sum(p.numel() for p in peft_model.parameters() if p.requires_grad)),
        "base_model": str(config.base),
    }
    return vector, digest, meta


def write_update(out: Path, client_id: str, vector: Sequence[float], digest: str, meta: dict[str, Any]) -> Path:
    """Write update.json with exactly client_id/vector/digest plus local debug files."""
    out.mkdir(parents=True, exist_ok=True)
    update = {"client_id": client_id, "vector": [float(v) for v in vector], "digest": digest}
    if set(update) != set(UPDATE_KEYS):
        raise RuntimeError("internal error: update.json key set is not exactly client_id/vector/digest")
    update_path = out / "update.json"
    update_path.write_text(json.dumps(update, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    (out / "run-meta.json").write_text(
        json.dumps(meta, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    return update_path


def save_client_adapter(peft_model, out: Path) -> Path:
    adapter_dir = out / "adapter"
    adapter_dir.mkdir(parents=True, exist_ok=True)
    peft_model.save_pretrained(str(adapter_dir))
    return adapter_dir


# --------------------------------------------------------------------------
# Self-test (no external data; uses the checked-in fixture).
# --------------------------------------------------------------------------


def _fixture_hf() -> Path:
    here = Path(__file__).resolve().parent
    return here.parent / "tests" / "fixtures" / "fl-tiny-llama" / "hf"


def self_test() -> int:
    failures: list[str] = []

    def check(label: str, condition: bool, detail: str = "") -> None:
        if condition:
            print(f"[PASS] trainer: {label}" + (f" - {detail}" if detail else ""))
        else:
            failures.append(label)
            print(f"[FAIL] trainer: {label}" + (f" - {detail}" if detail else ""))

    # Digest: SHA-256 over little-endian float64 bytes.
    vector = [0.25, -1.5, 2.0]
    expected = "sha256:" + hashlib.sha256(
        struct.pack("<d", 0.25) + struct.pack("<d", -1.5) + struct.pack("<d", 2.0)
    ).hexdigest()
    check("digest matches little-endian float64 bytes", update_digest(vector) == expected, expected)
    check("digest is deterministic", update_digest(vector) == update_digest(list(vector)))
    try:
        update_digest([0.0, math.inf])
        check("digest rejects non-finite values", False, "no RuntimeError")
    except ValueError:
        check("digest rejects non-finite values", True)

    # A loading: documented nested form and bare nested list.
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        nested = tmp_path / "A-nested.json"
        nested.write_text(
            json.dumps({"shape": list(A_SHAPE), "a": [[0.01 * (i + 1) for i in range(16)] for _ in range(4)]}),
            encoding="utf-8",
        )
        bare = tmp_path / "A-bare.json"
        bare.write_text(json.dumps([[0.5 * (i + 1) for i in range(16)] for _ in range(4)]), encoding="utf-8")
        try:
            loaded = load_adapter_a(nested, A_SHAPE)
            check("A.json nested 4x16 loads", len(loaded) == 4 and all(len(r) == 16 for r in loaded))
            check("A.json bare nested list loads", load_adapter_a(bare, A_SHAPE) == [[0.5 * (i + 1) for i in range(16)] for _ in range(4)])
            try:
                load_adapter_a(nested, (8, 8))
                check("A.json shape mismatch is rejected", False, "no RuntimeError")
            except RuntimeError:
                check("A.json shape mismatch is rejected", True)
            try:
                load_adapter_a(tmp_path / "missing.json", A_SHAPE)
                check("missing A.json is an error", False, "no RuntimeError")
            except RuntimeError:
                check("missing A.json is an error", True)
        except RuntimeError as exc:
            check("A.json loading helpers", False, str(exc))

    # Shape parsing.
    try:
        parsed = parse_adapter_shape('{"a":[4,16],"b":[16,4]}')
        check("adapter-shape parses to 4x16/16x4", parsed == {"a": A_SHAPE, "b": B_SHAPE})
    except RuntimeError as exc:
        check("adapter-shape parses to 4x16/16x4", False, str(exc))
    try:
        parse_adapter_shape('{"a":[8,8],"b":[8,8]}')
        check("wrong adapter-shape is rejected", False, "no RuntimeError")
    except RuntimeError:
        check("wrong adapter-shape is rejected", True)

    # End-to-end tiny run with the checked-in fixture: exact keys, 64 floats,
    # digest agreement, B-only trainability, deterministic repeat.
    base = _fixture_hf()
    if not base.is_dir():
        check("fixture present for end-to-end self-test", False, str(base))
    else:
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            data = tmp_path / "client.jsonl"
            data.write_text(
                "\n".join(
                    json.dumps({"text": f"fl beta self-test line {index} tiny llama token test"})
                    for index in range(8)
                )
                + "\n",
                encoding="utf-8",
            )
            a_path = tmp_path / "A.json"
            a_path.write_text(
                json.dumps(
                    {
                        "shape": list(A_SHAPE),
                        "a": [[0.01 * ((i * 7 + j) % 11) / 10.0 for j in range(16)] for i in range(4)],
                    }
                ),
                encoding="utf-8",
            )
            config = TrainerConfig(
                base=base,
                data=data,
                adapter_a=a_path,
                client_id="selftest",
                out=tmp_path / "out",
                steps=6,
                lr=0.02,
                seed=3,
                batch_size=2,
                max_length=32,
                save_adapter=False,
            )
            try:
                vector, digest, meta = train_update(config)
                update = {"client_id": config.client_id, "vector": vector, "digest": digest}
                check("self-test: update vector length is 64", len(vector) == 64, str(len(vector)))
                check("self-test: update key set is exact", set(update) == set(UPDATE_KEYS), brief_keys(update))
                check("self-test: digest recomputes", update_digest(vector) == digest, digest)
                check("self-test: vector is finite", all(math.isfinite(v) for v in vector))
                check(
                    "self-test: B-only trainability is 64 parameters",
                    meta["trainable_parameters"] == 64,
                    str(meta["trainable_parameters"]),
                )
                write_update(tmp_path / "out2", config.client_id, vector, digest, meta)
                written = json.loads((tmp_path / "out2" / "update.json").read_text(encoding="utf-8"))
                check(
                    "self-test: update.json has exactly client_id/vector/digest",
                    set(written) == set(UPDATE_KEYS),
                    brief_keys(written),
                )
                check("self-test: update.json vector/digest match", written["vector"] == vector and written["digest"] == digest)
                vector2, digest2, _ = train_update(config)
                check(
                    "self-test: repeat run is bit-identical (same seed/data/args)",
                    vector == vector2 and digest == digest2,
                    f"digest2={digest2}",
                )
            except Exception as exc:  # noqa: BLE001 - self-test reports, never tracebacks
                check("self-test: end-to-end trainer run", False, f"{type(exc).__name__}: {exc}")

    if failures:
        print(f"\nSELFTEST FAIL ({len(failures)} check(s)): {failures}", file=sys.stderr)
        return 1
    print("\nSELFTEST PASS")
    return 0


def brief_keys(obj: dict[str, Any]) -> str:
    return "{" + ", ".join(sorted(obj)) + "}"


# --------------------------------------------------------------------------
# CLI.
# --------------------------------------------------------------------------


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Thin HF Transformers+PEFT trainer for the FL Beta single-tensor LoRA.",
        epilog=(
            """Example (docs/PHASE3_FL_REAL_CONTRACT.md):
  fl_runtime_trainer.py --base tests/fixtures/fl-tiny-llama/hf
      --data client.jsonl --adapter-a A.json --adapter-shape '{"a":[4,16],"b":[16,4]}'
      --client-id c1 --out client1 --steps 80 --lr 0.02 --seed 1
Writes <out>/update.json with exactly client_id, vector (64 row-major floats of B) and
digest (sha256 over the 64 little-endian float64 values), plus an optional PEFT
adapter directory and run-meta.json.  Data stays local; only the flat B update
and its digest leave the client.
            """
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--base", type=Path, help="HF base checkpoint directory")
    parser.add_argument("--data", type=Path, help="local JSONL file with one {'text': ...} per line")
    parser.add_argument("--adapter-a", type=Path, help="shared A matrix JSON (4x16)")
    parser.add_argument("--adapter-shape", help='JSON like \'{"a":[4,16],"b":[16,4]}\'')
    parser.add_argument("--client-id", help="client identifier for update.json")
    parser.add_argument("--out", type=Path, help="client output directory")
    parser.add_argument("--steps", type=int, default=DEFAULT_STEPS)
    parser.add_argument("--lr", type=float, default=DEFAULT_LR)
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    parser.add_argument("--batch-size", type=int, default=DEFAULT_BATCH_SIZE)
    parser.add_argument("--max-length", type=int, default=DEFAULT_MAX_LENGTH)
    parser.add_argument("--no-save-adapter", action="store_true", help="skip writing the debug PEFT adapter directory")
    parser.add_argument("--self-test", action="store_true", help="run internal checks and exit")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.self_test:
        return self_test()

    missing = [
        flag
        for flag, value in (
            ("--base", args.base),
            ("--data", args.data),
            ("--adapter-a", args.adapter_a),
            ("--adapter-shape", args.adapter_shape),
            ("--client-id", args.client_id),
            ("--out", args.out),
        )
        if value is None
    ]
    if missing:
        print(
            "fl_runtime_trainer: error: the following arguments are required: " + ", ".join(missing),
            file=sys.stderr,
        )
        return 2

    try:
        if args.steps < 0:
            raise RuntimeError("--steps must be non-negative")
        if args.lr <= 0.0:
            raise RuntimeError("--lr must be positive")
        if args.batch_size < 1:
            raise RuntimeError("--batch-size must be >= 1")
        if args.max_length < 1:
            raise RuntimeError("--max-length must be >= 1")
        # Validate the documented adapter shape early (fails before any load).
        parse_adapter_shape(args.adapter_shape)
        config = TrainerConfig(
            base=args.base,
            data=args.data,
            adapter_a=args.adapter_a,
            client_id=args.client_id,
            out=args.out,
            steps=args.steps,
            lr=args.lr,
            seed=args.seed,
            batch_size=args.batch_size,
            max_length=args.max_length,
            save_adapter=not args.no_save_adapter,
        )
        vector, digest, meta = train_update(config)
        update_path = write_update(config.out, config.client_id, vector, digest, meta)
        print(
            f"client={config.client_id} target={TARGET_MODULE} "
            f"a={list(A_SHAPE)} b={list(B_SHAPE)} steps={config.steps} lr={config.lr} seed={config.seed} "
            f"examples={meta['examples']} trainable_params={meta['trainable_parameters']} "
            f"vector_len={len(vector)} digest={digest} update={update_path}"
        )
        return 0
    except Exception as exc:  # noqa: BLE001 - CLI must exit nonzero with a clear message
        print(f"fl_runtime_trainer: error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
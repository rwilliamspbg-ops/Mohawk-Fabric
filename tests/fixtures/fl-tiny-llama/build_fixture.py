#!/usr/bin/env python3
"""Rebuild tests/fixtures/fl-tiny-llama deterministically.

The checked-in fixture is the public upstream checkpoint
``hf-internal-testing/tiny-random-LlamaForCausalLM`` truncated from its 2
layers to the single layer 0 (the contract's "1-layer truncation"), saved as
an HF Transformers directory and converted to GGUF with llama.cpp's
``convert_hf_to_gguf.py``.

Usage:
    python3 build_fixture.py --out /tmp/fixture-rebuild
    python3 build_fixture.py --out /tmp/fixture-rebuild \
        --hf-source /tmp/tiny-full --llama-src /home/ryan/.local/llama/src

``--hf-source`` points at a local snapshot of the upstream model (any layout
that ``from_pretrained`` accepts, e.g. a ``snapshot_download`` directory).
When it is omitted the upstream repo is downloaded from the Hugging Face Hub
(needs network).  The script verifies that layer 0 of the rebuilt model is
bit-identical to the upstream checkpoint and that no layer-1 tensors remain,
then writes ``SHA256SUMS`` for every generated file.

Exit 0 only if the rebuild succeeds and the verification passes.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path

UPSTREAM_REPO = "hf-internal-testing/tiny-random-LlamaForCausalLM"
LAYERS_IN_UPSTREAM = 2
LAYER_KEPT = 0


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def run(command: list[str], cwd: Path | None = None) -> None:
    print("+", " ".join(command), flush=True)
    subprocess.run(command, cwd=str(cwd) if cwd else None, check=True)


def build(out_dir: Path, hf_source: Path | None, llama_src: Path) -> int:
    import torch
    from transformers import AutoModelForCausalLM, AutoTokenizer

    out_dir.mkdir(parents=True, exist_ok=True)
    hf_dir = out_dir / "hf"
    if hf_dir.exists():
        shutil.rmtree(hf_dir)
    hf_dir.mkdir(parents=True)

    if hf_source is not None:
        print(f"loading local upstream snapshot: {hf_source}")
        model = AutoModelForCausalLM.from_pretrained(str(hf_source))
        tokenizer = AutoTokenizer.from_pretrained(str(hf_source))
    else:
        from huggingface_hub import snapshot_download

        snapshot = Path(
            snapshot_download(
                UPSTREAM_REPO,
                local_dir=str(out_dir / "_upstream"),
                allow_patterns=[
                    "config.json",
                    "generation_config.json",
                    "model.safetensors",
                    "tokenizer.json",
                    "tokenizer_config.json",
                    "chat_template.jinja",
                ],
            )
        )
        print(f"downloaded upstream: {snapshot}")
        model = AutoModelForCausalLM.from_pretrained(str(snapshot))
        tokenizer = AutoTokenizer.from_pretrained(str(snapshot))

    if int(model.config.num_hidden_layers) != LAYERS_IN_UPSTREAM:
        raise SystemExit(
            f"expected the upstream {LAYERS_IN_UPSTREAM}-layer model, "
            f"found {model.config.num_hidden_layers}"
        )

    # Truncate: keep only layer 0.  Everything else (embeddings, norms, lm_head)
    # is layer-independent and stays bit-identical.
    upstream_state = {key: tensor.clone() for key, tensor in model.state_dict().items()}
    kept = [model.model.layers[LAYER_KEPT]]
    model.model.layers = torch.nn.ModuleList(kept)
    model.config.num_hidden_layers = LAYER_KEPT + 1
    model.config._attn_implementation = "eager"

    # The upstream tokenizer has no pad token; the fixture pins pad == eos so
    # the llama.cpp converter can write a valid GGUF metadata block (it rejects
    # an unset pad token id).  This is a fixture derivation detail, not a
    # change to the model weights.
    tokenizer.pad_token = tokenizer.eos_token
    model.config.pad_token_id = tokenizer.eos_token_id
    tokenizer.save_pretrained(str(hf_dir))
    model.save_pretrained(str(hf_dir))

    # Verify: 1 layer, no layer-1 tensors, and every kept tensor bit-identical
    # to the upstream checkpoint.
    truncated_state = model.state_dict()
    if any("layers.1." in key for key in truncated_state):
        raise SystemExit("rebuild still contains layer-1 tensors")
    if len(model.model.layers) != LAYER_KEPT + 1:
        raise SystemExit(f"expected 1 layer, found {len(model.model.layers)}")
    for key, tensor in upstream_state.items():
        if "layers.1." in key:
            continue
        if key not in truncated_state:
            raise SystemExit(f"missing tensor after truncation: {key}")
        if not torch.equal(tensor, truncated_state[key]):
            raise SystemExit(f"layer-independent tensor changed: {key}")
    for key in truncated_state:
        if "layers.1." in key:
            raise SystemExit(f"unexpected layer-1 tensor in rebuilt model: {key}")

    print(f"hf checkpoint: {hf_dir}")
    print(f"layers kept: {LAYER_KEPT + 1}; tensors: {len(truncated_state)}")

    converter = llama_src / "convert_hf_to_gguf.py"
    if not converter.is_file():
        raise SystemExit(f"llama.cpp converter not found: {converter}")
    run(
        [
            sys.executable,
            str(converter),
            str(hf_dir),
            "--outfile",
            str(out_dir / "base.gguf"),
            "--outtype",
            "f16",
        ]
    )

    # Write checksums for the generated files (relative paths).
    lines = []
    targets = [out_dir / "base.gguf"] + sorted((out_dir / "hf").glob("*")) if (out_dir / "hf").is_dir() else [out_dir / "base.gguf"]
    for path in targets:
        if not path.is_file():
            continue
        relative = path.relative_to(out_dir).as_posix()
        lines.append(f"{sha256_file(path)}  {relative}")
    (out_dir / "SHA256SUMS").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"wrote {out_dir / 'SHA256SUMS'} ({len(lines)} entries)")
    print(f"REBUILD OK: {out_dir}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--out",
        type=Path,
        default=Path(__file__).resolve().parent,
        help="output fixture directory (default: this directory)",
    )
    parser.add_argument(
        "--hf-source",
        type=Path,
        default=None,
        help="local snapshot of the upstream model (skips the Hub download)",
    )
    parser.add_argument(
        "--llama-src",
        type=Path,
        default=Path("/home/ryan/.local/llama/src"),
        help="llama.cpp source tree containing convert_hf_to_gguf.py",
    )
    args = parser.parse_args(argv)
    return build(args.out, args.hf_source, args.llama_src)


if __name__ == "__main__":
    raise SystemExit(main())
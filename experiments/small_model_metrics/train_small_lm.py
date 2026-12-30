#!/usr/bin/env python3
"""
Standalone tiny causal language-model experiment (training + metrics).

WHAT THIS IS
------------
A single-machine demonstration (CPU by default, CUDA when available): download/verify Tiny Shakespeare, tokenize
characters, train a small causal Transformer from scratch, and report
train/val loss, validation perplexity, bits-per-byte, and a few samples.
Optionally runs a clearly-labelled N-client FedAvg simulation (split rows, local
training, weight averaging, re-eval) against a centralized baseline.

WHAT THIS IS NOT
----------------
Not a product claim, not a federated-learning deployment, not a Mohawk Fabric
benchmark, and not evidence about product quality or security. The FedAvg block
is a toy simulation on one machine with plain PyTorch state-dict averaging; the
real FL protocol (authz, aggregation rules, privacy, robustness) is out of scope.

EXPERIMENT ONLY -- see README.md for dataset, hardware, commands and limits.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import platform

import numpy as np
import sys
import time
import tracemalloc
import urllib.request
from pathlib import Path
from typing import Iterable

import torch
from torch import nn

DATASET_URL = (
    "https://raw.githubusercontent.com/karpathy/char-rnn/master/"
    "data/tinyshakespeare/input.txt"
)
DATASET_EXPECTED_BYTES = 1_115_394
DATASET_EXPECTED_SHA256 = "86c4e6aa9db7c042ec79f339dcb96d42b0075e16b8fc2e86bf0ca57e2dc565ed"
LN2 = math.log(2.0)


# --------------------------------------------------------------------------- #
# Data
# --------------------------------------------------------------------------- #
def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def ensure_dataset(path: Path) -> tuple[Path, dict]:
    """Return (path, info). Downloads once if missing/empty; verifies sha256."""
    info: dict = {"url": DATASET_URL, "local_path": str(path)}
    if path.exists() and path.stat().st_size > 1000:
        info["source"] = "existing local file"
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".part")
        print(f"[data] downloading {DATASET_URL} -> {path}", flush=True)
        urllib.request.urlretrieve(DATASET_URL, tmp)
        tmp.replace(path)
        info["source"] = "downloaded"
    size = path.stat().st_size
    digest = sha256_file(path)
    info["bytes"] = size
    info["sha256"] = digest
    info["verified"] = size == DATASET_EXPECTED_BYTES and digest == DATASET_EXPECTED_SHA256
    if not info["verified"]:
        print(
            f"[data] WARNING: dataset checksum differs from expected "
            f"({size} bytes, {digest[:16]}...). Continuing with local file.",
            file=sys.stderr,
            flush=True,
        )
    return path, info


class CharTokenizer:
    """Character-level tokenizer (vocab = sorted unique characters)."""

    def __init__(self, text: str) -> None:
        self.itos: list[str] = sorted(set(text))
        self.stoi: dict[str, int] = {c: i for i, c in enumerate(self.itos)}
        self.vocab_size = len(self.itos)
        # UTF-8 byte length per token, used for exact bits-per-byte.
        self.token_bytes = torch.tensor(
            [len(c.encode("utf-8")) for c in self.itos], dtype=torch.long
        )

    def encode(self, text: str) -> list[int]:
        unknown = sorted(set(text) - set(self.stoi))
        if unknown:
            raise ValueError(f"text contains characters outside vocab: {unknown!r}")
        return [self.stoi[c] for c in text]

    def decode(self, ids: Iterable[int]) -> str:
        return "".join(self.itos[i] for i in ids)


def make_windows(ids: list[int], seq_len: int, stride: int | None = None) -> torch.Tensor:
    """Non-overlapping (stride=seq_len by default) windows of length seq_len+1."""
    stride = seq_len if stride is None else stride
    if len(ids) < seq_len + 1:
        raise ValueError(f"corpus too short: {len(ids)} tokens < {seq_len + 1}")
    n = 1 + (len(ids) - seq_len - 1) // stride
    windows = torch.empty((n, seq_len + 1), dtype=torch.long)
    for i in range(n):
        windows[i] = torch.tensor(ids[i * stride : i * stride + seq_len + 1], dtype=torch.long)
    return windows


def split_windows(
    windows: torch.Tensor, val_fraction: float, seed: int
) -> tuple[torch.Tensor, torch.Tensor]:
    g = torch.Generator().manual_seed(seed)
    perm = torch.randperm(len(windows), generator=g)
    n_val = max(1, int(round(len(windows) * val_fraction)))
    val_idx, train_idx = perm[:n_val], perm[n_val:]
    return windows[train_idx].contiguous(), windows[val_idx].contiguous()


def dirichlet_counts(
    n: int,
    clients: int,
    alpha: float,
    min_windows: int,
    seed: int,
) -> list[int]:
    """Non-overlapping client counts from a Dirichlet(alpha) partition."""
    rng = np.random.default_rng(seed)
    prop = rng.dirichlet([alpha] * clients)
    counts = np.floor(prop * n).astype(int)
    minw = min(min_windows, n // clients)
    counts = np.maximum(counts, minw)
    diff = n - int(counts.sum())
    if diff > 0:
        counts[int(np.argmax(prop))] += diff
    elif diff < 0:
        for i in np.argsort(prop)[::-1]:
            if diff == 0:
                break
            removable = counts[i] - minw
            if removable <= 0:
                continue
            take = min(removable, -diff)
            counts[i] -= take
            diff += take
    return counts.tolist()


# --------------------------------------------------------------------------- #
# Model
# --------------------------------------------------------------------------- #
class TinyCausalLM(nn.Module):
    """Small decoder-only Transformer: 4 layers, d_model 192, 4 heads, FFN 768."""

    def __init__(
        self,
        vocab_size: int,
        d_model: int = 192,
        n_layers: int = 4,
        n_heads: int = 4,
        ffn_dim: int = 768,
        max_len: int = 128,
        dropout: float = 0.0,
    ) -> None:
        super().__init__()
        self.max_len = max_len
        self.tok_emb = nn.Embedding(vocab_size, d_model)
        self.pos_emb = nn.Embedding(max_len, d_model)
        layer = nn.TransformerEncoderLayer(
            d_model=d_model,
            nhead=n_heads,
            dim_feedforward=ffn_dim,
            dropout=dropout,
            activation="gelu",
            batch_first=True,
            norm_first=False,
        )
        self.encoder = nn.TransformerEncoder(layer, num_layers=n_layers)
        self.ln_f = nn.LayerNorm(d_model)
        self.head = nn.Linear(d_model, vocab_size, bias=False)
        self.head.weight = self.tok_emb.weight  # weight tying
        self.apply(self._init_weights)

    @staticmethod
    def _init_weights(module: nn.Module) -> None:
        if isinstance(module, nn.Linear):
            nn.init.normal_(module.weight, std=0.02)
            if module.bias is not None:
                nn.init.zeros_(module.bias)
        elif isinstance(module, nn.Embedding):
            nn.init.normal_(module.weight, std=0.02)

    def forward(self, idx: torch.Tensor, targets: torch.Tensor | None = None):
        b, t = idx.shape
        if t > self.max_len:
            raise ValueError(f"sequence length {t} > max_len {self.max_len}")
        pos = torch.arange(t, device=idx.device)
        x = self.tok_emb(idx) + self.pos_emb(pos)[None, :, :]
        # bool attn mask: True = position not allowed to attend (causal).
        causal = torch.triu(
            torch.ones((t, t), dtype=torch.bool, device=idx.device), diagonal=1
        )
        h = self.encoder(x, mask=causal)
        logits = self.head(self.ln_f(h))
        loss = None
        if targets is not None:
            loss = nn.functional.cross_entropy(
                logits.reshape(-1, logits.size(-1)), targets.reshape(-1)
            )
        return logits, loss


# --------------------------------------------------------------------------- #
# Train / eval
# --------------------------------------------------------------------------- #
def train_epochs(
    model: nn.Module,
    windows: torch.Tensor,
    epochs: int,
    batch_size: int,
    lr: float,
    device: torch.device,
    optimizer: torch.optim.Optimizer | None = None,
    grad_clip: float = 1.0,
    deadline: float | None = None,
    log_every: int = 0,
    tag: str = "train",
    eval_set: torch.Tensor | None = None,
    token_bytes: torch.Tensor | None = None,
    history: list | None = None,
) -> tuple[float, int, bool]:
    """Train for up to `epochs` epochs. Returns (mean train nats/token, updates, truncated)."""
    if optimizer is None:
        optimizer = torch.optim.AdamW(model.parameters(), lr=lr, weight_decay=0.01)
    model.train()
    total_updates = 0
    truncated = False
    last_loss = float("nan")
    for epoch in range(epochs):
        if deadline is not None and time.time() > deadline:
            truncated = True
            break
        order = torch.randperm(len(windows))
        epoch_nats, epoch_tokens = 0.0, 0
        for start in range(0, len(order), batch_size):
            if deadline is not None and time.time() > deadline:
                truncated = True
                break
            batch = order[start : start + batch_size]
            x = windows[batch][:, :-1].to(device)
            y = windows[batch][:, 1:].to(device)
            _, loss = model(x, y)
            optimizer.zero_grad(set_to_none=True)
            loss.backward()
            nn.utils.clip_grad_norm_(model.parameters(), grad_clip)
            optimizer.step()
            epoch_nats += loss.item() * y.numel()
            epoch_tokens += y.numel()
            total_updates += 1
        if truncated:
            break
        last_loss = epoch_nats / max(1, epoch_tokens)
        if eval_set is not None and token_bytes is not None and history is not None:
            metrics = evaluate(model, eval_set, batch_size, device, token_bytes)
            history.append({"epoch": epoch + 1, "train_nats_per_token": last_loss, **metrics})
        if log_every and (epoch + 1) % log_every == 0:
            print(f"  [{tag}] epoch {epoch + 1}/{epochs} train_nats/token {last_loss:.4f}", flush=True)
    return last_loss, total_updates, truncated


@torch.no_grad()
def evaluate(
    model: nn.Module,
    windows: torch.Tensor,
    batch_size: int,
    device: torch.device,
    token_bytes: torch.Tensor,
) -> dict:
    """Return nats/token, bits/byte, perplexity, and raw counts for a window set."""
    model.eval()
    total_nats, total_tokens, total_bytes = 0.0, 0, 0
    for start in range(0, len(windows), batch_size):
        batch = windows[start : start + batch_size].to(device)
        x, y = batch[:, :-1], batch[:, 1:]
        _, loss = model(x, y)
        total_nats += loss.item() * y.numel()
        total_tokens += y.numel()
        total_bytes += int(token_bytes[y].sum().item())
    mean_nats = total_nats / max(1, total_tokens)
    return {
        "nats_per_token": mean_nats,
        "bits_per_byte": total_nats / (total_bytes * LN2) if total_bytes else float("nan"),
        "perplexity": math.exp(mean_nats),
        "tokens": total_tokens,
        "bytes": total_bytes,
    }


@torch.no_grad()
def generate(
    model: nn.Module,
    tokenizer: CharTokenizer,
    prompt: str,
    max_new_tokens: int = 200,
    temperature: float = 0.8,
    top_k: int = 40,
    seed: int = 0,
    device: torch.device = torch.device("cpu"),
) -> str:
    torch.manual_seed(seed)
    model.eval()
    ids = torch.tensor([tokenizer.encode(prompt)], dtype=torch.long, device=device)
    for _ in range(max_new_tokens):
        window = ids[:, -model.max_len :]
        logits, _ = model(window)
        logits = logits[0, -1, :] / temperature
        if top_k and top_k < logits.numel():
            kth = torch.topk(logits, top_k).values[-1]
            logits = torch.where(logits < kth, torch.full_like(logits, float("-inf")), logits)
        probs = logits.softmax(dim=-1)
        nxt = torch.multinomial(probs, num_samples=1).view(1, 1)
        ids = torch.cat([ids, nxt], dim=1)
    return tokenizer.decode(ids[0].tolist())


def fedavg_weight_average(client_states: list[dict]) -> dict:
    """Uniform average of client state dicts (all clients equal weight)."""
    avg: dict = {}
    for key in client_states[0]:
        avg[key] = torch.stack([s[key].float() for s in client_states], dim=0).mean(dim=0)
        if avg[key].dtype != client_states[0][key].dtype:
            avg[key] = avg[key].to(client_states[0][key].dtype)
    return avg


# --------------------------------------------------------------------------- #
# Main experiment
# --------------------------------------------------------------------------- #
def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    p.add_argument("--data", type=Path, default=None,
                   help="path to a UTF-8 text corpus (default: download Tiny Shakespeare)")
    p.add_argument("--outdir", type=Path, default=None,
                   help="output dir for results.json/samples.txt (default: script dir)")
    p.add_argument("--seq-len", type=int, default=128)
    p.add_argument("--batch-size", type=int, default=32)
    p.add_argument("--lr", type=float, default=1e-3)
    p.add_argument("--weight-decay", type=float, default=0.01)
    p.add_argument("--epochs", type=int, default=12, help="centralized epochs")
    p.add_argument("--fedavg-rounds", type=int, default=None,
                   help="FedAvg rounds (default: --epochs)")
    p.add_argument("--local-epochs", type=int, default=1, help="local epochs per FedAvg round")
    p.add_argument("--clients", type=int, default=2)
    p.add_argument("--non-iid-alpha", type=float, default=0.0,
                   help="Dirichlet alpha for client partitioning; 0 = IID random chunks")
    p.add_argument("--client-min-windows", type=int, default=50,
                   help="minimum windows per client for non-IID splits")
    p.add_argument("--val-fraction", type=float, default=0.1)
    p.add_argument("--d-model", type=int, default=192)
    p.add_argument("--n-layers", type=int, default=4)
    p.add_argument("--n-heads", type=int, default=4)
    p.add_argument("--ffn-dim", type=int, default=768)
    p.add_argument("--dropout", type=float, default=0.0)
    p.add_argument("--device", choices=["auto", "cpu", "cuda"], default="auto",
                   help="auto uses CUDA when available, otherwise CPU")
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--threads", type=int, default=min(8, os.cpu_count() or 1))
    p.add_argument("--time-budget", type=float, default=1500.0, help="seconds; 0 = no limit")
    p.add_argument("--no-fedavg", action="store_true")
    p.add_argument("--generate-tokens", type=int, default=200)
    p.add_argument("--log-every", type=int, default=0)
    return p.parse_args()


def hardware_info() -> dict:
    info = {
        "platform": platform.platform(),
        "machine": platform.machine(),
        "python": sys.version.split()[0],
        "cpu_count_logical": os.cpu_count(),
        "torch_threads": torch.get_num_threads(),
        "torch": torch.__version__,
        "cuda_available": torch.cuda.is_available(),
    }
    try:
        import ctypes
        import ctypes.wintypes as w

        class MEM(ctypes.Structure):
            _fields_ = [
                ("dwLength", w.DWORD),
                ("dwMemoryLoad", w.DWORD),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullFreePhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullFreePageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]

        mem = MEM()
        mem.dwLength = ctypes.sizeof(MEM)
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(mem))
        info["ram_total_gb"] = round(mem.ullTotalPhys / 1e9, 1)
    except Exception:
        pass
    return info


def main() -> int:
    args = parse_args()
    torch.set_num_threads(args.threads)
    torch.manual_seed(args.seed)
    if args.device == "cuda":
        device = torch.device("cuda")
    elif args.device == "auto":
        device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    else:
        device = torch.device("cpu")
    if device.type == "cuda":
        torch.cuda.reset_peak_memory_stats()
    script_dir = Path(__file__).resolve().parent
    outdir = args.outdir or script_dir
    outdir.mkdir(parents=True, exist_ok=True)
    data_path = args.data or (script_dir / "data" / "tinyshakespeare.txt")

    t0 = time.time()
    tracemalloc.start()
    deadline = t0 + args.time_budget if args.time_budget > 0 else None

    print("=" * 78)
    print("standalone tiny causal-LM experiment (not product FL / not a quality claim)")
    print("=" * 78, flush=True)
    print(f"[env] {json.dumps(hardware_info())}", flush=True)

    data_path, data_info = ensure_dataset(data_path)
    text = data_path.read_text(encoding="utf-8")
    tokenizer = CharTokenizer(text)
    ids = tokenizer.encode(text)
    print(f"[data] {data_path.name}: {len(text):,} chars, vocab {tokenizer.vocab_size}, "
          f"{data_info['bytes']:,} bytes, verified={data_info['verified']}", flush=True)

    windows = make_windows(ids, args.seq_len)
    train_w, val_w = split_windows(windows, args.val_fraction, args.seed)
    print(f"[data] windows: {len(windows):,} total | train {len(train_w):,} | val {len(val_w):,}",
          flush=True)

    model = TinyCausalLM(
        vocab_size=tokenizer.vocab_size,
        d_model=args.d_model,
        n_layers=args.n_layers,
        n_heads=args.n_heads,
        ffn_dim=args.ffn_dim,
        max_len=args.seq_len,
        dropout=args.dropout,
    ).to(device)
    n_params = sum(p.numel() for p in model.parameters())
    print(f"[model] {args.n_layers} layers d_model={args.d_model} heads={args.n_heads} "
          f"ffn={args.ffn_dim} seq={args.seq_len} params={n_params:,}", flush=True)

    optimizer = torch.optim.AdamW(
        model.parameters(), lr=args.lr, weight_decay=args.weight_decay
    )

    print(f"[train] centralized: {args.epochs} epochs, batch {args.batch_size}, lr {args.lr}",
          flush=True)
    centralized_history: list = []
    centralized_start = time.time()
    train_loss, train_updates, truncated = train_epochs(
        model,
        train_w,
        epochs=args.epochs,
        batch_size=args.batch_size,
        lr=args.lr,
        device=device,
        optimizer=optimizer,
        deadline=deadline,
        log_every=args.log_every,
        tag="centralized",
        eval_set=val_w,
        token_bytes=tokenizer.token_bytes,
        history=centralized_history,
    )
    centralized_elapsed = time.time() - centralized_start
    centralized = evaluate(model, val_w, args.batch_size, device, tokenizer.token_bytes)
    train_metrics = evaluate(model, train_w, args.batch_size, device, tokenizer.token_bytes)
    print(f"[centralized] train_nats/token {train_metrics['nats_per_token']:.4f} | "
          f"val_nats/token {centralized['nats_per_token']:.4f} | "
          f"val_ppl {centralized['perplexity']:.2f} | "
          f"val_bpb {centralized['bits_per_byte']:.4f}", flush=True)

    samples: list[dict] = []
    prompts = ["ROMEO:", "First Citizen:", "All:"]
    for i, prompt in enumerate(prompts):
        gen = generate(
            model,
            tokenizer,
            prompt,
            max_new_tokens=args.generate_tokens,
            temperature=0.8,
            top_k=40,
            seed=args.seed + i,
            device=device,
        )
        samples.append({"prompt": prompt, "generation": gen, "seed": args.seed + i})

    fedavg_block = None
    fedavg_rounds = args.fedavg_rounds if args.fedavg_rounds is not None else args.epochs
    if not args.no_fedavg:
        print(f"\n[fedavg] {args.clients} clients, {fedavg_rounds} rounds x "
              f"{args.local_epochs} local epoch(s), partitioned train data", flush=True)
        # Split train rows (windows) across clients, disjoint.
        g = torch.Generator().manual_seed(args.seed + 1)
        perm = torch.randperm(len(train_w), generator=g)
        if args.non_iid_alpha > 0:
            counts = dirichlet_counts(
                len(train_w), args.clients, args.non_iid_alpha,
                args.client_min_windows, args.seed + 1,
            )
            chunks = torch.split(perm, counts)
            split_desc = (
                f"Dirichlet(alpha={args.non_iid_alpha:g}) non-IID window partition "
                f"({args.clients} clients, min {args.client_min_windows} windows)"
            )
        else:
            chunks = torch.chunk(perm, args.clients)
            split_desc = "disjoint random split of centralized train windows (IID)"
        client_windows = [train_w[c].contiguous() for c in chunks]
        client_sizes = [len(cw) for cw in client_windows]
        print(f"  split: {split_desc}", flush=True)
        for c, cw in enumerate(client_windows):
            print(f"  client {c}: {len(cw):,} windows", flush=True)

        client_models = [
            TinyCausalLM(
                vocab_size=tokenizer.vocab_size,
                d_model=args.d_model,
                n_layers=args.n_layers,
                n_heads=args.n_heads,
                ffn_dim=args.ffn_dim,
                max_len=args.seq_len,
                dropout=args.dropout,
            ).to(device)
            for _ in range(args.clients)
        ]
        client_opts = [
            torch.optim.AdamW(m.parameters(), lr=args.lr, weight_decay=args.weight_decay)
            for m in client_models
        ]
        global_model = TinyCausalLM(
            vocab_size=tokenizer.vocab_size,
            d_model=args.d_model,
            n_layers=args.n_layers,
            n_heads=args.n_heads,
            ffn_dim=args.ffn_dim,
            max_len=args.seq_len,
            dropout=args.dropout,
        ).to(device)
        fedavg_updates = 0
        round_metrics: list = []
        for r in range(fedavg_rounds):
            if deadline is not None and time.time() > deadline:
                print("  [fedavg] time budget reached, stopping rounds early", flush=True)
                break
            client_losses = []
            for c in range(args.clients):
                client_models[c].load_state_dict(global_model.state_dict())
                train_loss, updates, _ = train_epochs(
                    client_models[c],
                    client_windows[c],
                    epochs=args.local_epochs,
                    batch_size=args.batch_size,
                    lr=args.lr,
                    device=device,
                    optimizer=client_opts[c],
                    deadline=None,
                )
                fedavg_updates += updates
                client_losses.append({
                    "client": c,
                    "windows": len(client_windows[c]),
                    "train_loss": round(float(train_loss), 6),
                })
            avg_state = fedavg_weight_average(
                [m.state_dict() for m in client_models]
            )
            global_model.load_state_dict(avg_state)
            m = evaluate(global_model, val_w, args.batch_size, device, tokenizer.token_bytes)
            round_metrics.append({"round": r + 1, "val": m, "clients": client_losses})
            print(f"  round {r + 1}/{fedavg_rounds} val_nats/token {m['nats_per_token']:.4f} "
                  f"ppl {m['perplexity']:.2f} bpb {m['bits_per_byte']:.4f}", flush=True)
        fedavg_metrics = evaluate(global_model, val_w, args.batch_size, device, tokenizer.token_bytes)
        fedavg_train = evaluate(global_model, train_w, args.batch_size, device, tokenizer.token_bytes)
        fedavg_block = {
            "label": f"standalone {args.clients}-client FedAvg simulation (toy, single machine)",
            "clients": args.clients,
            "rounds": fedavg_rounds,
            "local_epochs_per_round": args.local_epochs,
            "client_split": split_desc,
            "non_iid_alpha": args.non_iid_alpha if args.non_iid_alpha > 0 else None,
            "client_sizes": client_sizes,
            "client_final_train_losses": [
                c["train_loss"] for c in round_metrics[-1]["clients"]
            ] if round_metrics else [],
            "aggregation": "uniform mean of client state dicts (FedSGD-style averaging)",
            "centralized_optimizer_updates": train_updates,
            "fedavg_optimizer_updates": fedavg_updates,
            "val": fedavg_metrics,
            "train": fedavg_train,
            "round_metrics": round_metrics,
            "note": (
                f"Toy simulation: one process, {args.clients} in-memory models, plain weight averaging. "
                "Not a product FL deployment and not a claim about Mohawk Fabric quality, "
                "security, or real-client behavior."
            ),
        }
        print(f"[fedavg] final val_nats/token {fedavg_metrics['nats_per_token']:.4f} | "
              f"val_ppl {fedavg_metrics['perplexity']:.2f} | "
              f"val_bpb {fedavg_metrics['bits_per_byte']:.4f}", flush=True)

    elapsed = time.time() - t0
    train_tokens = len(train_w) * args.seq_len * args.epochs
    _, tracemalloc_peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    cuda_peak = torch.cuda.max_memory_allocated() if device.type == "cuda" else 0
    results = {
        "schema": "small-model-metrics/1",
        "experiment": "standalone-tiny-causal-lm",
        "status": "completed" if not truncated else "completed_time_budget_truncated",
        "is_product_claim": False,
        "is_federated_deployment": False,
        "disclaimer": (
            "Standalone single-machine experiment for metrics/teaching only. Not a product "
            "claim, not a federated-learning deployment, not a Mohawk Fabric quality or "
            "security benchmark."
        ),
        "generated_at_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "elapsed_seconds": round(elapsed, 1),
        "throughput": {
            "centralized_tokens_processed": train_tokens,
            "centralized_tokens_per_second": round(train_tokens / max(centralized_elapsed, 1e-9), 1),
            "centralized_updates_per_second": round(train_updates / max(centralized_elapsed, 1e-9), 3),
            "wall_tokens_per_second": round(train_tokens / max(elapsed, 1e-9), 1),
            "peak_tracemalloc_mb": round(tracemalloc_peak / 1e6, 1),
            "peak_cuda_allocated_mb": round(cuda_peak / 1e6, 1) if cuda_peak else 0,
        },
        "hardware": hardware_info(),
        "environment": {
            "torch": torch.__version__,
            "threads": args.threads,
            "device": str(device),
            "cuda_available": torch.cuda.is_available(),
        },
        "dataset": {
            "name": "Tiny Shakespeare (char-rnn)",
            "url": DATASET_URL,
            "local_path": str(data_path),
            "bytes": data_info["bytes"],
            "sha256": data_info["sha256"],
            "checksum_verified": data_info["verified"],
            "characters": len(text),
            "vocab_size": tokenizer.vocab_size,
            "seq_len": args.seq_len,
            "train_windows": len(train_w),
            "val_windows": len(val_w),
            "val_fraction": args.val_fraction,
            "seed": args.seed,
        },
        "model": {
            "type": "decoder-only Transformer (nn.TransformerEncoder, causal mask, tied embeddings)",
            "n_layers": args.n_layers,
            "d_model": args.d_model,
            "n_heads": args.n_heads,
            "ffn_dim": args.ffn_dim,
            "max_len": args.seq_len,
            "dropout": args.dropout,
            "params": n_params,
        },
        "training": {
            "optimizer": "AdamW",
            "lr": args.lr,
            "weight_decay": args.weight_decay,
            "batch_size": args.batch_size,
            "epochs": args.epochs,
            "fedavg_rounds": fedavg_rounds,
            "clients": args.clients,
            "non_iid_alpha": args.non_iid_alpha,
            "grad_clip": 1.0,
            "centralized_optimizer_updates": train_updates,
            "time_budget_seconds": args.time_budget,
            "time_budget_truncated": truncated,
        },
        "metrics": {
            "centralized": {
                "train": train_metrics,
                "val": centralized,
                "val_loss_vs_train_gap_nats": centralized["nats_per_token"]
                - train_metrics["nats_per_token"],
                "per_epoch": centralized_history,
            },
            "fedavg_rounds": fedavg_rounds,
        },
        "fedavg": fedavg_block,
        "samples": samples,
        "reproduce": {
            "command": "python3 experiments/small_model_metrics/train_small_lm.py "
                       f"--epochs {args.epochs} --clients {args.clients} "
                       f"--non-iid-alpha {args.non_iid_alpha} --data {data_path}",
        },
    }

    results_path = outdir / "results.json"
    results_path.write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")

    lines = [
        "Small causal-LM experiment -- samples",
        "=" * 78,
        f"model: {args.n_layers}L d_model={args.d_model} heads={args.n_heads} "
        f"params={n_params:,} | seq={args.seq_len} | vocab={tokenizer.vocab_size}",
        f"centralized val: loss {centralized['nats_per_token']:.4f} nats/token, "
        f"ppl {centralized['perplexity']:.2f}, bpb {centralized['bits_per_byte']:.4f}",
        "decoding: temperature 0.8, top-k 40, one sample per prompt (seeded)",
        "",
    ]
    for i, s in enumerate(samples, 1):
        lines.append(f"--- sample {i} | prompt {s['prompt']!r} | seed {s['seed']} ---")
        lines.append(s["generation"])
        lines.append("")
    if fedavg_block is not None:
        lines += [
            "--- FedAvg simulation (toy, standalone) ---",
            f"clients={args.clients} rounds={args.fedavg_rounds if args.fedavg_rounds is not None else args.epochs} "
            f"local_epochs={args.local_epochs} updates={fedavg_updates}",
            f"split={split_desc}",
            f"client_sizes={client_sizes}",
            f"val loss {fedavg_metrics['nats_per_token']:.4f} nats/token, "
            f"ppl {fedavg_metrics['perplexity']:.2f}, bpb {fedavg_metrics['bits_per_byte']:.4f}",
            "Not a product FL deployment or quality claim.",
            "",
        ]
    samples_path = outdir / "samples.txt"
    samples_path.write_text("\n".join(lines), encoding="utf-8")

    print(f"\n[out] wrote {results_path}", flush=True)
    print(f"[out] wrote {samples_path}", flush=True)
    print(f"[done] {elapsed:.1f}s elapsed", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
#!/usr/bin/env python3
import argparse, json, os, pickle, socket, struct, time
from pathlib import Path
import torch

from wan_netem import Link

def recv_exact(s, n):
    b = bytearray()
    while len(b) < n:
        c = s.recv(n - len(b))
        if not c: raise ConnectionError("short read")
        b.extend(c)
    return bytes(b)

def send_msg(s, obj):
    p = pickle.dumps(obj, protocol=pickle.HIGHEST_PROTOCOL)
    s.sendall(struct.pack(">I", len(p)) + p)
    return len(p)

def recv_msg(s):
    (n,) = struct.unpack(">I", recv_exact(s, 4))
    return pickle.loads(recv_exact(s, n))

def make_data(n, dim, seed, true_w):
    g = torch.Generator().manual_seed(seed)
    x = torch.randn(n, dim, generator=g)
    y = x @ true_w + 0.1 * torch.randn(n, 1, generator=g)
    return x, y

def train_local(x, y, w, b, steps, lr, batch, seed):
    g = torch.Generator().manual_seed(seed)
    n = x.shape[0]
    for _ in range(steps):
        idx = torch.randperm(n, generator=g)[:batch]
        xb, yb = x[idx], y[idx]
        err = xb @ w + b - yb
        w = w - lr * (xb.t() @ err / batch)
        b = b - lr * err.mean()
    return w, b

def evaluate(x, y, w, b):
    with torch.no_grad():
        return float(torch.mean((x @ w + b - y) ** 2))

def server(args):
    true_w = torch.randn(args.dim, 1, generator=torch.Generator().manual_seed(123))
    x, y = make_data(args.eval_samples, args.dim, 999, true_w)
    w, b = torch.zeros(args.dim, 1), torch.zeros(1)
    s = socket.socket(); s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind((args.host, args.port)); s.listen(args.clients)
    print(f"server listening {args.host}:{args.port} clients={args.clients} rounds={args.rounds} latency_ms={args.latency_ms} loss_prob={args.loss_prob}", flush=True)
    conns = []
    for _ in range(args.clients):
        c, addr = s.accept(); conns.append((c, addr)); print("client", addr, flush=True)
    links = [Link(c, loss_prob=args.loss_prob, latency_ms=args.latency_ms,
                 timeout=args.ack_timeout, max_retries=args.max_retries)
             for c, _ in conns]
    rounds = []
    t0 = time.time()
    for r in range(args.rounds):
        rt = time.time(); bytes_up = 0
        model = (w, b)
        model_bytes = len(pickle.dumps(model, protocol=pickle.HIGHEST_PROTOCOL))
        for link in links:
            link.send(model)
        bytes_up += model_bytes * len(links)
        updates = [link.recv() for link in links]
        bytes_up += sum(len(pickle.dumps(u, protocol=pickle.HIGHEST_PROTOCOL)) for u in updates)
        wn = torch.zeros_like(w); bn = torch.zeros_like(b)
        for uw, ub in updates:
            wn += uw; bn += ub
        wn /= len(updates); bn /= len(updates)
        w, b = wn, bn
        dt = time.time() - rt
        rounds.append({"round": r + 1, "seconds": dt, "bytes": bytes_up, "throughput_mbps": bytes_up * 8 / dt / 1e6 if dt else 0})
        print(json.dumps(rounds[-1]), flush=True)
    out = {"mode": "server", "clients": args.clients, "rounds": args.rounds, "dim": args.dim,
           "latency_ms": args.latency_ms, "loss_prob": args.loss_prob,
           "ack_timeout": args.ack_timeout, "max_retries": args.max_retries,
           "total_seconds": time.time() - t0, "bytes_total": sum(q["bytes"] for q in rounds),
           "final_mse": evaluate(x, y, w, b), "per_round": rounds,
           "link_stats": [link.stats for link in links]}
    Path(args.outdir).mkdir(parents=True, exist_ok=True)
    (Path(args.outdir) / "server.json").write_text(json.dumps(out, indent=2) + "\n")
    print("SERVER_DONE", json.dumps({"total_seconds": out["total_seconds"], "bytes_total": out["bytes_total"], "final_mse": out["final_mse"]}), flush=True)
    for c, _ in conns: c.close()
    s.close()

def _client_one(args):
    true_w = torch.randn(args.dim, 1, generator=torch.Generator().manual_seed(123))
    x, y = make_data(args.samples, args.dim, 1000 + args.client_id, true_w)
    w, b = torch.zeros(args.dim, 1), torch.zeros(1)
    s = None
    for attempt in range(300):
        try:
            s = socket.create_connection((args.server_host, args.server_port), timeout=10); break
        except OSError:
            time.sleep(0.2)
    if s is None: raise RuntimeError("could not connect")
    link = Link(s, loss_prob=args.loss_prob, latency_ms=args.latency_ms,
                timeout=args.ack_timeout, max_retries=args.max_retries)
    rounds = []; t0 = time.time()
    for r in range(args.rounds):
        rt = time.time(); w, b = link.recv()
        w, b = train_local(x, y, w, b, args.local_steps, args.lr, args.batch, args.seed + args.client_id)
        link.send((w, b))
        dt = time.time() - rt
        rounds.append({"round": r + 1, "seconds": dt, "bytes_down": len(pickle.dumps((w, b), protocol=pickle.HIGHEST_PROTOCOL)), "bytes_up": len(pickle.dumps((w, b), protocol=pickle.HIGHEST_PROTOCOL))})
        print(json.dumps({"client_id": args.client_id, **rounds[-1]}), flush=True)
    out = {"mode": "client", "client_id": args.client_id, "server_host": args.server_host, "server_port": args.server_port,
           "rounds": args.rounds, "latency_ms": args.latency_ms, "loss_prob": args.loss_prob,
           "ack_timeout": args.ack_timeout, "max_retries": args.max_retries,
           "total_seconds": time.time() - t0, "per_round": rounds,
           "final_mse_local": evaluate(x, y, w, b), "link_stats": link.stats}
    Path(args.outdir).mkdir(parents=True, exist_ok=True)
    (Path(args.outdir) / f"client_{args.client_id}.json").write_text(json.dumps(out, indent=2) + "\n")
    print("CLIENT_DONE", json.dumps({"client_id": args.client_id, "total_seconds": out["total_seconds"], "final_mse_local": out["final_mse_local"]}), flush=True)
    s.close()

def client(args):
    if args.client_count <= 1:
        return _client_one(args)
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=args.client_count) as ex:
        list(ex.map(lambda i: _client_one(argparse.Namespace(**{**vars(args), "client_id": i})),
                   range(args.client_count)))

def main():
    p = argparse.ArgumentParser()
    p.add_argument("--role", choices=["server", "client"], required=True)
    p.add_argument("--host", default="0.0.0.0")
    p.add_argument("--port", type=int, default=50051)
    p.add_argument("--server-host", default="127.0.0.1")
    p.add_argument("--server-port", type=int, default=50051)
    p.add_argument("--rounds", type=int, default=20)
    p.add_argument("--clients", type=int, default=3)
    p.add_argument("--dim", type=int, default=64)
    p.add_argument("--samples", type=int, default=200)
    p.add_argument("--eval-samples", type=int, default=512)
    p.add_argument("--lr", type=float, default=0.1)
    p.add_argument("--local-steps", type=int, default=5)
    p.add_argument("--batch", type=int, default=64)
    p.add_argument("--client-id", type=int, default=0)
    p.add_argument("--client-count", type=int, default=1)
    p.add_argument("--latency-ms", type=float, default=0.0,
                   help="Emulated one-way latency applied by this endpoint on sends.")
    p.add_argument("--loss-prob", type=float, default=0.0,
                   help="Probability this endpoint drops each data frame or ACK (0 disables).")
    p.add_argument("--ack-timeout", type=float, default=2.0,
                   help="Seconds to wait for a message ACK before retransmitting.")
    p.add_argument("--max-retries", type=int, default=100,
                   help="Maximum send attempts per message before failing.")
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--outdir", default="/root/results")
    a = p.parse_args()
    server(a) if a.role == "server" else client(a)

if __name__ == "__main__":
    main()
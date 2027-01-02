# WAN tunnel teardown / cost — 2027-01-02

- Primary 69483545 and second 69483551 destroyed.
- Tunnel, RPC servers, and temporary model/llama processes stopped.
- Temporary private key `/root/.ssh/id_ed25519_tunnel` removed from the second host.
- `vastai show instances` reports **0 running instances**.

Invoice rows for this run:

| Instance | GPU | Storage | Download | Upload | Subtotal |
|---|---:|---:|---:|---:|---:|
| 69483545 | 0.295 | 0.026 | 0.017 | — | 0.338 |
| 69483551 | 0.208 | 0.019 | 0.025 | 0.001 | 0.253 |
| **Total** | | | | | **0.591** |

Account credit after this run: **$8.55132195401**. Account total spend shown by Vast: **-$11.45**.
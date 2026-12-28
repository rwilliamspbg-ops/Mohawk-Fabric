#!/usr/bin/env python3
"""Generate a bounded binary seed corpus for the Rust frame-parser harness.

Frames follow crates/ghostlink-core/src/protocol.rs:
  header = ether_type(u16 LE) | kind(u8) | version(u8) | crc32(u32 LE) of payload
  payload <= 256 bytes, frame <= 264 bytes.
"""

import argparse
import pathlib
import struct
import zlib

ETHERNET_TYPE = 0x9000
PROTOCOL_VERSION = 1


def frame(kind: int, payload: bytes, *, bad_crc: bool = False, version: int = PROTOCOL_VERSION) -> bytes:
    crc = zlib.crc32(payload) & 0xFFFFFFFF
    if bad_crc:
        crc ^= 0x1
    return struct.pack("<HBBI", ETHERNET_TYPE, kind, version, crc) + payload


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default="build/fuzz/corpus")
    args = parser.parse_args()

    out = pathlib.Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    seeds = {
        "01-valid-discovery.bin": frame(1, b"node-1"),
        "02-valid-health.bin": frame(4, b"ok"),
        "03-truncated-header.bin": frame(1, b"node-1")[:3],
        "04-bad-crc.bin": frame(2, b"join-payload", bad_crc=True),
        "05-unknown-kind.bin": frame(200, b"x"),
        "06-bad-version.bin": frame(1, b"node-1", version=99),
        "07-empty.bin": b"",
        "08-oversized-payload.bin": frame(1, b"A" * 300),
        "09-exact-max.bin": frame(1, b"B" * 256),
    }
    for name, data in seeds.items():
        (out / name).write_bytes(data)
    print(f"wrote {len(seeds)} seeds to {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
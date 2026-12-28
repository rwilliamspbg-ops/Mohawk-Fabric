#!/usr/bin/env python3
"""Fail the core build if AGPL/Affero code enters the core build graph."""

import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
SKIP_DIRS = {".git", "target"}
EXTENSIONS = {".rs", ".go", ".toml", ".mod", ".sum", ".lock"}
NEEDLES = ("agpl-3.0", "agpl-3.0-or-later", "affero gnu", "gnu affero")


def main() -> int:
    failures = []
    for path in ROOT.rglob("*"):
        if not path.is_file() or path.suffix not in EXTENSIONS:
            continue
        if any(part in SKIP_DIRS for part in path.parts):
            continue
        text = path.read_text(errors="ignore").lower()
        hits = [needle for needle in NEEDLES if needle in text]
        if hits:
            failures.append((path.relative_to(ROOT), hits))

    if failures:
        for rel, hits in failures:
            print(f"core license gate: {rel} contains {hits}", file=sys.stderr)
        print(
            "The core must contain no AGPL/Affero code. Move it to the separate "
            "mohawk-fabric-afxd repository/release.",
            file=sys.stderr,
        )
        return 1

    print("core license gate ok: no AGPL/Affero in source/manifests")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
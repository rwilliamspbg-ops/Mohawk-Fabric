#!/usr/bin/env python3
"""Generate or check the bridge contract hash manifest."""

import hashlib
import json
import pathlib
import sys


ROOT = pathlib.Path(__file__).resolve().parents[1]
BRIDGE = ROOT / "bridge"


def sha256(path: pathlib.Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def build_manifest() -> dict:
    version = json.loads((BRIDGE / "bridge_contract.version.json").read_text())
    paths = ["bridge_contract.schema.json", "bridge_contract.version.json"]
    example_names = sorted(p.name for p in (BRIDGE / "examples").glob("*.json"))
    paths.extend(f"examples/{name}" for name in example_names)

    artifacts = {}
    for rel in paths:
        full = rel if rel.startswith("bridge/") else f"bridge/{rel}"
        artifacts[full] = {"sha256": sha256(ROOT / full)}

    return {
        "contract_version": version["contract_version"],
        "artifacts": artifacts,
    }


def main() -> int:
    manifest = build_manifest()
    out = BRIDGE / "bridge_contract.manifest.json"

    if "--check" in sys.argv:
        current = json.loads(out.read_text())
        if current != manifest:
            print("bridge contract manifest is stale; run scripts/gen_manifest.py", file=sys.stderr)
            return 1
        print("bridge contract manifest ok")
        return 0

    out.write_text(json.dumps(manifest, indent=2) + "\n")
    print(f"wrote {out.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
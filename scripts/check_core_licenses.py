#!/usr/bin/env python3
"""Fail the core build if AGPL/Affero code enters the core build graph.

Scans source and manifest/lockfile extensions. Generated build/dist output and
vendor trees are skipped because they are not source or first-party manifests.
A packaging manifest is exempt only when it explicitly documents the separate
AGPL plugin as "not bundled"/"separate repository"; a manifest that merely
names an AGPL license (for example as a dependency) is still scanned.
Documentation prose is not scanned: it may discuss licensing without containing
a copyleft license file or dependency entry.
"""

import fnmatch
import pathlib
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[1]
SKIP_DIRS = {".git", "target", "build", "dist", "node_modules", "vendor"}
# Release packaging metadata documents the separate AGPL plugin as
# "not bundled"; it is the only exempt path, and only when it says so.
EXCLUDE_PATTERNS = ("release/*/packaging-manifest.json",)
NON_BUNDLED_MARKERS = (
    "not bundled",
    "not shipped",
    "not included",
    "separate repository",
    "separate plugin",
    "separate process",
)
EXTENSIONS = {".rs", ".go", ".toml", ".mod", ".sum", ".lock", ".json", ".yaml", ".yml"}
NEEDLES = ("agpl-3.0", "agpl-3.0-or-later", "affero gnu", "gnu affero")


def is_non_bundled_declaration(text: str) -> bool:
    """True only for packaging metadata that documents the plugin as external."""
    lowered = text.lower()
    if "agpl" not in lowered:
        return False
    return any(marker in lowered for marker in NON_BUNDLED_MARKERS)


def excluded(path: pathlib.Path, root: pathlib.Path) -> bool:
    rel = path.relative_to(root)
    if not any(fnmatch.fnmatch(str(rel), pattern) for pattern in EXCLUDE_PATTERNS):
        return False
    return is_non_bundled_declaration(path.read_text(errors="ignore"))


def scan(root: pathlib.Path) -> tuple[list[tuple[pathlib.Path, list[str]]], int]:
    failures: list[tuple[pathlib.Path, list[str]]] = []
    files = 0
    for path in root.rglob("*"):
        if not path.is_file() or path.suffix not in EXTENSIONS:
            continue
        if any(part in SKIP_DIRS for part in path.parts):
            continue
        if excluded(path, root):
            continue
        files += 1
        text = path.read_text(errors="ignore").lower()
        hits = [needle for needle in NEEDLES if needle in text]
        if hits:
            failures.append((path, hits))
    return failures, files


def self_test() -> int:
    """Prove the gate fails on a manifest/lockfile leak and passes clean trees."""
    with tempfile.TemporaryDirectory() as tmp:
        root = pathlib.Path(tmp)
        (root / "leak.rs").write_text("// deliberately AGPL-3.0 test fixture\n")
        (root / "manifest.yaml").write_text("dependencies:\n  - name: bad\n    license: affero gnu\n")
        (root / "clean.rs").write_text("// Apache-2.0\n")
        (root / "notes.md").write_text("Prose mentioning AGPL-3.0 must not be scanned.\n")
        (root / "release" / "1.0.0").mkdir(parents=True)
        (root / "release" / "1.0.0" / "packaging-manifest.json").write_text(
            '{"plugin": "AGPL-3.0-or-later, separate repository/process, not bundled"}\n'
        )
        (root / "release" / "1.0.0" / "evil.rs").write_text("// AGPL-3.0 leaked source\n")
        (root / "release" / "1.0.1").mkdir()
        # Same filename, no non-bundled marker: must be scanned, not exempted.
        (root / "release" / "1.0.1" / "packaging-manifest.json").write_text(
            '{"plugin": "AGPL-3.0-or-later"}\n'
        )
        failures, _ = scan(root)
        leaked = {str(path.relative_to(root)) for path, _ in failures}
        if not {
            "leak.rs",
            "manifest.yaml",
            "release/1.0.0/evil.rs",
            "release/1.0.1/packaging-manifest.json",
        } <= leaked:
            print("license gate self-test FAIL: manifest/lockfile/source leak not detected", file=sys.stderr)
            return 1
        if "notes.md" in leaked:
            print("license gate self-test FAIL: documentation prose was scanned", file=sys.stderr)
            return 1
        if "release/1.0.0/packaging-manifest.json" in leaked:
            print("license gate self-test FAIL: generated packaging manifest was scanned", file=sys.stderr)
            return 1

        clean = pathlib.Path(tmp) / "clean"
        clean.mkdir()
        (clean / "ok.rs").write_text("// Apache-2.0\n")
        (clean / "Cargo.lock").write_text("# this is a comment, not a lockfile with copyleft\n")
        if scan(clean)[0]:
            print("license gate self-test FAIL: clean tree was flagged", file=sys.stderr)
            return 1

    print("license gate self-test ok: manifests/lockfiles scanned, docs prose ignored, clean tree passes")
    return 0


def main() -> int:
    if "--self-test" in sys.argv:
        return self_test()

    failures, files = scan(ROOT)
    if failures:
        for path, hits in failures:
            print(f"core license gate: {path} contains {hits}", file=sys.stderr)
        print(
            f"core license gate: {len(failures)} offending file(s) across {files} scanned files",
            file=sys.stderr,
        )
        print("The core must contain no AGPL/Affero code. Move it to the separate", file=sys.stderr)
        print("mohawk-fabric-afxd repository/release.", file=sys.stderr)
        return 1

    print(f"core license gate ok: no AGPL/Affero in {files} source/manifest/lockfile files")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
#!/usr/bin/env python3
"""Generate CycloneDX 1.6 SBOMs for Mohawk Fabric core.

Go components come from `go version -m` on the built coordinator binary.
Rust components come from `cargo metadata` (falling back to Cargo.lock when
metadata is unavailable), including the workspace and registry graph.

`binary` builds the Go control plane and Gateway and records each artifact's
SHA-256/SHA-512, Go toolchain, build flags, and VCS revision. `image` scans a
locally built container image with pinned syft (1.19.0) for OS packages and
binaries (inventory only; the vulnerability scan is Agent-Security's grype
job and is not duplicated here).

The separate AGPL plugin is never merged into a core SBOM. For the plugin path,
run this script against the plugin checkout with an explicit --name/--version:

    python3 scripts/sbom.py rust --manifest /path/to/mohawk-fabric-afxd/Cargo.toml \
        --out plugin.cdx.json --name mohawk-fabric-afxd --version 1.2.3

That file is a separate, controlled artifact for the plugin repository/release.

Usage:
  python3 scripts/sbom.py all --out build/sbom
  python3 scripts/sbom.py go --module-dir control-plane --out build/sbom/go.cdx.json
  python3 scripts/sbom.py rust --manifest Cargo.toml --out build/sbom/rust.cdx.json
  python3 scripts/sbom.py binary --out build/sbom/binary.cdx.json --version 1.0.3
  python3 scripts/sbom.py image --image mohawk-fabric-control-plane:1.0.3 \
      --out build/sbom/image.cdx.json --version 1.0.3
  python3 scripts/sbom.py check --dir build/sbom
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import pathlib
import platform
import shlex
import shutil
import subprocess
import sys
import tarfile
import tomllib
import uuid
from datetime import datetime, timezone
from typing import Any

ROOT = pathlib.Path(__file__).resolve().parents[1]
TOOL = {
    "type": "program",
    "name": "mohawk-fabric-sbom",
    "version": "1.0.0",
    "manufacturer": {"name": "Mohawk Fabric"},
}

# Pinned syft for image SBOMs (inventory only; the vulnerability scan remains
# Agent-Security's grype job and is not duplicated here). Auto-install is
# pinned to linux/amd64; other arches must install syft themselves.
SYFT_VERSION = "1.19.0"
SYFT_SHA256_AMD64 = "8a7afb8d83accb7c07fe80e3b716ed12e820be0aaf7fbc8f21dd3e61683ab5db"
SYFT_TARBALL_SHA256_AMD64 = "1dec148ea36aef68a866e35528974b5dbc106ba0b545f1a262ad977d48294637"
SYFT_URL = (
    "https://github.com/anchore/syft/releases/download/v{ver}/"
    "syft_{ver}_linux_{arch}.tar.gz"
)
TOOL_DIR = ROOT / "build" / "tools"


class SbomError(Exception):
    pass


def run(cmd: list[str], cwd: pathlib.Path | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, cwd=cwd, text=True, capture_output=True, check=False)


def git_sha() -> str:
    try:
        return subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True, stderr=subprocess.DEVNULL
        ).strip()
    except (subprocess.CalledProcessError, FileNotFoundError):
        return ""


def purl_component(
    ctype: str,
    name: str,
    version: str,
    purl: str | None = None,
    hashes: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    comp: dict[str, Any] = {"type": ctype, "name": name, "version": version}
    if purl:
        comp["purl"] = purl
        comp["bom-ref"] = purl
    if hashes:
        comp["hashes"] = hashes
    return comp


def go_components(module_dir: pathlib.Path, binary: pathlib.Path, main_name: str, main_version: str) -> dict[str, Any]:
    proc = run(["go", "version", "-m", str(binary)])
    if proc.returncode != 0:
        raise SbomError(f"go version -m failed for {binary}: {proc.stderr.strip()}")

    deps: list[tuple[str, str]] = []
    for line in proc.stdout.splitlines():
        if not line.startswith("\tdep\t"):
            continue
        parts = line.split("\t")
        if len(parts) < 3:
            continue
        path, version = parts[1], parts[2]
        if version.startswith("(") or version == "devel":
            continue
        if "=>" in version:
            path, version = version.split("=>", 1)
        deps.append((path, version))

    module_proc = run(["go", "list", "-m", "-f", "{{.Path}} {{.Version}}"], cwd=module_dir)
    module_path = module_path_version = ""
    if module_proc.returncode == 0:
        fields = module_proc.stdout.split()
        if len(fields) >= 1:
            module_path = fields[0]
        if len(fields) >= 2 and not fields[1].startswith("("):
            module_path_version = fields[1]

    components = [
        purl_component(
            "application",
            main_name,
            main_version,
            f"pkg:golang/{module_path or module_name_from(main_name)}@{main_version}",
        )
    ]
    refs = [components[0]["bom-ref"]]
    for path, version in deps:
        comp = purl_component("library", path, version, f"pkg:golang/{path}@{version}")
        components.append(comp)
        refs.append(comp["bom-ref"])

    return {
        "components": components,
        "dependencies": [{"ref": components[0]["bom-ref"], "dependsOn": refs[1:]}],
        "_module_path": module_path,
    }


def module_name_from(main_name: str) -> str:
    return main_name.lower().replace(" ", "-")


def rust_packages(manifest: pathlib.Path) -> tuple[list[dict[str, Any]], dict[str, list[str]]]:
    """Return (packages, deps-by-package-name) from cargo metadata, or Cargo.lock fallback."""
    manifest = manifest.resolve()
    proc = run(
        ["cargo", "metadata", "--locked", "--format-version", "1", "--manifest-path", str(manifest)],
        cwd=manifest.parent,
    )
    if proc.returncode == 0:
        meta = json.loads(proc.stdout)
        packages = meta.get("packages", [])
        nodes = meta.get("resolve", {}).get("nodes", [])
        id_to_pkg = {p["id"]: p for p in packages}
        deps: dict[str, list[str]] = {}
        for node in nodes:
            pkg = id_to_pkg.get(node["id"])
            if not pkg:
                continue
            purl = f"pkg:cargo/{pkg['name']}@{pkg['version']}"
            dep_ids = [
                d["pkg"] if isinstance(d, dict) else d
                for d in node.get("deps", [])
            ]
            deps[purl] = [
                f"pkg:cargo/{id_to_pkg[dep_id]['name']}@{id_to_pkg[dep_id]['version']}"
                for dep_id in dep_ids
                if dep_id in id_to_pkg
            ]
        return packages, deps

    # Offline / metadata-unavailable fallback: parse Cargo.lock (authoritative
    # versions and checksums for registry packages).
    lock = manifest.parent / "Cargo.lock"
    if not lock.is_file():
        raise SbomError(f"cargo metadata failed and no Cargo.lock found: {proc.stderr.strip()}")
    lock_data = tomllib.loads(lock.read_text())
    workspace = workspace_names(manifest)
    packages = []
    for pkg in lock_data.get("package", []):
        if not pkg.get("source") and pkg["name"] not in workspace:
            continue
        packages.append(
            {
                "name": pkg["name"],
                "version": pkg["version"],
                "source": pkg.get("source"),
                "checksum": pkg.get("checksum"),
                "id": f"package:{pkg['name']}::{pkg['version']}",
            }
        )
    deps = {f"pkg:cargo/{p['name']}@{p['version']}": [] for p in packages}
    return packages, deps


def workspace_names(manifest: pathlib.Path) -> set[str]:
    try:
        data = tomllib.loads(manifest.read_text())
    except Exception:
        return set()
    names: set[str] = set()
    members = data.get("workspace", {}).get("members", [])
    for member in members:
        path = (manifest.parent / member / "Cargo.toml").resolve()
        if path.is_file():
            try:
                names.add(tomllib.loads(path.read_text())["package"]["name"])
            except Exception:
                pass
    # Also include the root package if this manifest is a package.
    if "package" in data:
        names.add(data["package"]["name"])
    return names


def rust_components(manifest: pathlib.Path, root_name: str, root_version: str) -> dict[str, Any]:
    packages, deps = rust_packages(manifest)
    components: list[dict[str, Any]] = []
    for pkg in packages:
        hashes = [{"algorithm": "sha256", "digest": pkg["checksum"]}] if pkg.get("checksum") else []
        components.append(
            purl_component(
                "library",
                pkg["name"],
                pkg["version"],
                f"pkg:cargo/{pkg['name']}@{pkg['version']}",
                hashes,
            )
        )
    root_purl = f"pkg:cargo/{root_name}@{root_version}"
    if not any(c.get("purl") == root_purl for c in components):
        components.append(purl_component("library", root_name, root_version, root_purl))
    # Deterministic order: workspace/core first, then name/version.
    components.sort(key=lambda c: (c["name"], c["version"]))
    dep_list = [{"ref": root_purl, "dependsOn": deps.get(root_purl, [])}]
    for purl, depends in deps.items():
        if depends:
            dep_list.append({"ref": purl, "dependsOn": depends})
    return {"components": components, "dependencies": dep_list}


def build_go_sbom(module_dir: pathlib.Path, out_path: pathlib.Path, name: str, version: str) -> dict[str, Any]:
    out_path = out_path.resolve()
    binary = out_path.parent / ".bin" / "mohawk-federationd"
    binary.parent.mkdir(parents=True, exist_ok=True)
    proc = run(["go", "build", "-trimpath", "-o", str(binary), "./cmd/federationd"], cwd=module_dir)
    if proc.returncode != 0:
        raise SbomError(f"go build failed: {proc.stderr.strip()}")
    doc = go_components(module_dir, binary, name, version)
    return finalize(doc, name, version)


def build_rust_sbom(manifest: pathlib.Path, out_path: pathlib.Path, name: str, version: str) -> dict[str, Any]:
    doc = rust_components(manifest, name, version)
    return finalize(doc, name, version)


def sha256_file(path: pathlib.Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def sha512_file(path: pathlib.Path) -> str:
    digest = hashlib.sha512()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _syft_version(binary: pathlib.Path) -> str:
    proc = run([str(binary), "--version"])
    if proc.returncode != 0:
        return ""
    for line in proc.stdout.splitlines():
        if line.startswith("Version:"):
            return line.split(":", 1)[1].strip()
    return ""


def ensure_syft() -> pathlib.Path:
    """Return pinned syft, installing build/tools/syft when necessary."""
    candidate = shutil.which("syft")
    if candidate and _syft_version(pathlib.Path(candidate)) == SYFT_VERSION:
        return pathlib.Path(candidate)
    local = TOOL_DIR / "syft"
    if local.is_file() and os.access(local, os.X_OK) and _syft_version(local) == SYFT_VERSION:
        return local
    if platform.machine() not in ("x86_64", "amd64"):
        raise SbomError(
            f"image SBOMs need syft {SYFT_VERSION}; auto-install is pinned to linux/amd64 "
            f"only. Install syft {SYFT_VERSION} yourself or run on amd64."
        )
    TOOL_DIR.mkdir(parents=True, exist_ok=True)
    archive = TOOL_DIR / f"syft-{SYFT_VERSION}-linux-amd64.tar.gz"
    url = SYFT_URL.format(ver=SYFT_VERSION, arch="amd64")
    print(f"sbom: installing pinned syft {SYFT_VERSION} (linux/amd64)")
    proc = run(["curl", "-fsSL", "--retry", "3", "-o", str(archive), url])
    if proc.returncode != 0:
        raise SbomError(f"syft download failed: {proc.stderr.strip()}")
    if sha256_file(archive) != SYFT_TARBALL_SHA256_AMD64:
        archive.unlink(missing_ok=True)
        raise SbomError("syft archive sha256 mismatch")
    with tarfile.open(archive) as tf:
        member = next((m for m in tf.getmembers() if pathlib.Path(m.name).name == "syft"), None)
        if member is None:
            raise SbomError("syft archive contains no syft binary")
        member.name = "syft"
        try:
            tf.extract(member, path=TOOL_DIR, filter="data")
        except TypeError:  # Python < 3.12 has no extract filter
            tf.extract(member, path=TOOL_DIR)
    os.chmod(TOOL_DIR / "syft", 0o755)
    if sha256_file(TOOL_DIR / "syft") != SYFT_SHA256_AMD64:
        raise SbomError("installed syft sha256 mismatch")
    return TOOL_DIR / "syft"


def module_path(module_dir: pathlib.Path) -> str:
    proc = run(["go", "list", "-m"], cwd=module_dir)
    if proc.returncode == 0:
        fields = proc.stdout.splitlines()
        if fields:
            return fields[0].strip()
    go_mod = module_dir / "go.mod"
    if go_mod.is_file():
        for line in go_mod.read_text().splitlines():
            if line.startswith("module "):
                return line.split(None, 1)[1].strip()
    return ""


def build_binary(module_dir: pathlib.Path, pkg: str, out: pathlib.Path) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    proc = run(["go", "build", "-trimpath", "-o", str(out), pkg], cwd=module_dir)
    if proc.returncode != 0:
        raise SbomError(f"go build {pkg} failed: {proc.stderr.strip()}")


def go_build_info(binary: pathlib.Path) -> dict[str, str]:
    proc = run(["go", "version", "-m", str(binary)])
    if proc.returncode != 0:
        raise SbomError(f"go version -m failed for {binary}: {proc.stderr.strip()}")
    lines = proc.stdout.splitlines()
    info: dict[str, str] = {}
    if lines and ": " in lines[0]:
        info["go"] = lines[0].split(": ", 1)[1]
    for line in lines[1:]:
        parts = line.split("\t")
        if len(parts) >= 3 and parts[-2] == "build":
            key, _, value = parts[-1].partition("=")
            info[key] = value or parts[-1]
    return info


def build_binary_sbom(
    module_dir: pathlib.Path,
    binaries: dict[str, str],
    out_path: pathlib.Path,
    name: str,
    version: str,
) -> dict[str, Any]:
    """CycloneDX for built Go binaries: hashes, build info, VCS revision."""
    module_dir = module_dir.resolve()
    mod_path = module_path(module_dir)
    bin_dir = out_path.parent / ".bin"
    components: list[dict[str, Any]] = []
    last_info: dict[str, str] = {}
    for filename, pkg in binaries.items():
        binary = (bin_dir / filename).resolve()
        build_binary(module_dir, pkg, binary)
        info = go_build_info(binary)
        last_info = info
        purl_pkg = pkg.lstrip("./")
        purl = (
            f"pkg:golang/{mod_path}/{purl_pkg}@{version}"
            if purl_pkg
            else f"pkg:golang/{mod_path}@{version}"
        )
        components.append(
            {
                "type": "application",
                "name": filename,
                "version": version,
                "purl": purl,
                "bom-ref": purl,
                "hashes": [
                    {"algorithm": "sha256", "digest": sha256_file(binary)},
                    {"algorithm": "sha512", "digest": sha512_file(binary)},
                ],
                "properties": [
                    {"name": "mohawk:filename", "value": filename},
                    {"name": "mohawk:sourcePackage", "value": pkg},
                    {"name": "mohawk:goVersion", "value": info.get("go", "")},
                    {"name": "mohawk:vcsRevision", "value": info.get("vcs.revision", "")},
                    {"name": "mohawk:vcsModified", "value": info.get("vcs.modified", "")},
                    {"name": "mohawk:cgoEnabled", "value": info.get("CGO_ENABLED", "")},
                    {"name": "mohawk:goos", "value": info.get("GOOS", "")},
                    {"name": "mohawk:goarch", "value": info.get("GOARCH", "")},
                    {"name": "mohawk:buildFlags", "value": "-trimpath"},
                ],
            }
        )
    doc = {"components": components, "dependencies": []}
    merged = finalize(doc, name, version)
    merged["dependencies"].insert(0, {"ref": "root", "dependsOn": [c["bom-ref"] for c in components]})
    merged["metadata"]["component"]["properties"] = [
        {"name": "mohawk:coverage", "value": "built Go binaries (hashes, build info, VCS revision)"},
        {"name": "mohawk:binaryCount", "value": str(len(components))},
        {"name": "mohawk:goToolchain", "value": last_info.get("go", "")},
    ]
    return merged


def image_ref_digest(image_ref: str) -> tuple[str, str]:
    """Return (repo digest, image id) for a locally present image."""
    for tool in ("docker", "podman"):
        proc = run([tool, "image", "inspect", "--format", "{{index .RepoDigests 0}}", image_ref])
        if proc.returncode == 0 and proc.stdout.strip():
            return proc.stdout.strip(), ""
        proc = run([tool, "image", "inspect", "--format", "{{.Id}}", image_ref])
        if proc.returncode == 0 and proc.stdout.strip():
            return "", proc.stdout.strip()
    raise SbomError(
        f"cannot inspect image {image_ref}: neither docker nor podman sees it "
        "(build it first, e.g. `make docker-build VERSION=$(cat VERSION)`)"
    )


def scan_image(syft: pathlib.Path, image_ref: str) -> tuple[str, str]:
    """Scan an image, falling back to a docker-archive when syft cannot reach
    the daemon (common with rootless/remote daemons while docker CLI works)."""
    proc = run([str(syft), image_ref, "-o", "cyclonedx-json", "-q"])
    if proc.returncode == 0:
        return proc.stdout, ""
    archive = TOOL_DIR / f"sbom-image-{os.getpid()}.tar"
    save = run(["docker", "save", image_ref, "-o", str(archive)])
    if save.returncode == 0 and archive.is_file():
        print("sbom: docker daemon inaccessible to syft; scanning a docker-archive copy")
        proc = run([str(syft), f"docker-archive:{archive}", "-o", "cyclonedx-json", "-q"])
        archive.unlink(missing_ok=True)
        if proc.returncode == 0:
            return proc.stdout, ""
    return "", (proc.stderr or save.stderr or "syft failed").strip()


IMAGE_BINARIES = {
    "mohawk-control-plane": "/usr/local/bin/mohawk-control-plane",
    "mohawk-gateway": "/usr/local/bin/mohawk-gateway",
}
BINARY_PURLS = {
    "mohawk-control-plane": "pkg:golang/mohawk-fabric/control-plane@{tag}",
    "mohawk-gateway": "pkg:golang/mohawk-fabric/control-plane/cmd/gateway@{tag}",
}


def image_binary_hashes(image_ref: str, entries: dict[str, str]) -> dict[str, dict[str, str]]:
    """Hash executables inside a local image so the image SBOM carries digests."""
    if not entries:
        return {}
    script = "; ".join(
        f"printf '%s\\t%s\\t%s\\n' {shlex.quote(name)} "
        f"$(sha256sum {shlex.quote(path)} | cut -d' ' -f1) "
        f"$(sha512sum {shlex.quote(path)} | cut -d' ' -f1)"
        for name, path in entries.items()
    )
    for tool in ("docker", "podman"):
        proc = run([tool, "run", "--rm", "--entrypoint", "/bin/sh", image_ref, "-c", script])
        if proc.returncode == 0:
            out: dict[str, dict[str, str]] = {}
            for line in proc.stdout.splitlines():
                parts = line.split("\t")
                if len(parts) == 3 and parts[1] and parts[2]:
                    out[parts[0]] = {"sha256": parts[1], "sha512": parts[2]}
            return out
    return {}


def build_image_sbom(image_ref: str, out_path: pathlib.Path, name: str, version: str) -> dict[str, Any]:
    syft = ensure_syft()
    print(f"sbom: syft {SYFT_VERSION} scanning {image_ref}")
    stdout, stderr = scan_image(syft, image_ref)
    if not stdout:
        raise SbomError(f"syft failed for {image_ref}: {stderr}")
    doc = json.loads(stdout)
    repo_digest, image_id = image_ref_digest(image_ref)
    digest = repo_digest or image_id
    image_name = image_ref.split("/")[-1]
    repo, _, tag = image_name.rpartition(":")
    if not repo:
        repo, tag = image_name, "latest"
    image_comp = {
        "bom-ref": "mohawk-image",
        "type": "container",
        "name": repo,
        "version": tag,
        "purl": f"pkg:oci/{repo}@{tag}",
        "properties": [
            {"name": "mohawk:imageRef", "value": image_ref},
            {"name": "mohawk:imageDigest", "value": digest},
            {"name": "mohawk:syftVersion", "value": SYFT_VERSION},
        ],
    }
    components = list(doc.get("components") or []) + [image_comp]
    # syft's Go catalog records module build info but not always file hashes for
    # executables in the image; hash the in-image binaries explicitly so the
    # image SBOM carries artifact digests too.
    hashed = image_binary_hashes(image_ref, IMAGE_BINARIES)
    if not hashed:
        print("sbom: warning: could not hash in-image binaries (no /bin/sh or docker access)")
    for filename, bin_digest in hashed.items():
        components.append(
            {
                "bom-ref": f"mohawk-bin-{filename}",
                "type": "application",
                "name": filename,
                "version": tag,
                "purl": BINARY_PURLS.get(filename, f"pkg:golang/mohawk-fabric/control-plane@{tag}"),
                "hashes": [
                    {"algorithm": "sha256", "digest": bin_digest["sha256"]},
                    {"algorithm": "sha512", "digest": bin_digest["sha512"]},
                ],
                "properties": [
                    {"name": "mohawk:inImagePath", "value": IMAGE_BINARIES[filename]},
                    {"name": "mohawk:imageDigest", "value": digest},
                ],
            }
        )
    # Keep syft's dependency graph (all refs resolve) and anchor the image
    # component so the document has a single, named container root.
    doc["components"] = components
    doc["metadata"]["component"] = image_comp
    return doc


def validate_image_cdx(path: pathlib.Path, require_prefixes: list[str]) -> list[str]:
    errors = validate_cdx(path, require_prefixes or ["pkg:oci/"])
    try:
        data = json.loads(path.read_text())
    except Exception:
        return errors
    component = (data.get("metadata") or {}).get("component") or {}
    if component.get("type") != "container":
        errors.append(f"{path}: metadata.component.type must be container")
    if not any(p.get("name") == "mohawk:imageDigest" for p in component.get("properties") or []):
        errors.append(f"{path}: metadata.component lacks mohawk:imageDigest")
    return errors


def finalize(doc: dict[str, Any], name: str, version: str) -> dict[str, Any]:
    components = doc["components"]
    refs = [c["bom-ref"] for c in components if "bom-ref" in c]
    root = {
        "bom-ref": "root",
        "type": "application",
        "name": name,
        "version": version,
    }
    sha = git_sha()
    if sha:
        root["purl"] = f"pkg:github/mohawk-fabric/mohawk-fabric@{sha}"
    deps = doc.get("dependencies", [])
    root_deps = [d["ref"] for d in deps if d.get("ref") in refs]
    all_deps = {"root": root_deps}
    for dep in deps:
        all_deps[dep["ref"]] = dep.get("dependsOn", [])
    return {
        "bomFormat": "CycloneDX",
        "specVersion": "1.6",
        "serialNumber": f"urn:uuid:{uuid.uuid4()}",
        "version": 1,
        "metadata": {
            "timestamp": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "tools": [TOOL],
            "component": root,
        },
        "components": [root] + components,
        "dependencies": [{"ref": "root", "dependsOn": root_deps}]
        + [{"ref": ref, "dependsOn": deps_list} for ref, deps_list in all_deps.items() if ref != "root"],
    }


def merge_sbom(go_doc: dict[str, Any], rust_doc: dict[str, Any], name: str, version: str) -> dict[str, Any]:
    components: dict[str, dict[str, Any]] = {}
    for doc in (go_doc, rust_doc):
        for comp in doc["components"]:
            if comp.get("bom-ref") == "root":
                continue  # the merged document supplies its own root component
            ref = comp.get("bom-ref") or comp.get("purl") or f"item-{len(components)}"
            comp.setdefault("bom-ref", ref)
            components.setdefault(comp["bom-ref"], comp)

    deps: dict[str, list[str]] = {}
    for doc in (go_doc, rust_doc):
        for dep in doc.get("dependencies", []):
            deps.setdefault(dep["ref"], [])
            for item in dep.get("dependsOn", []):
                if item not in deps[dep["ref"]]:
                    deps[dep["ref"]].append(item)

    sha = git_sha()
    root = {
        "bom-ref": "root",
        "type": "application",
        "name": name,
        "version": version,
    }
    if sha:
        root["purl"] = f"pkg:github/mohawk-fabric/mohawk-fabric@{sha}"
    components.setdefault("root", root)
    return {
        "bomFormat": "CycloneDX",
        "specVersion": "1.6",
        "serialNumber": f"urn:uuid:{uuid.uuid4()}",
        "version": 1,
        "metadata": {
            "timestamp": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "tools": [TOOL],
            "component": root,
        },
        "components": list(components.values()),
        "dependencies": [{"ref": "root", "dependsOn": deps.get("root", [])}]
        + [{"ref": ref, "dependsOn": items} for ref, items in deps.items() if ref != "root"],
    }


def validate_cdx(path: pathlib.Path, require_prefixes: list[str]) -> list[str]:
    try:
        data = json.loads(path.read_text())
    except Exception as e:
        return [f"{path}: invalid JSON: {e}"]
    errors: list[str] = []
    if data.get("bomFormat") != "CycloneDX":
        errors.append(f"{path}: bomFormat must be CycloneDX")
    if data.get("specVersion") not in ("1.5", "1.6"):
        errors.append(f"{path}: unsupported specVersion {data.get('specVersion')!r}")
    if not isinstance(data.get("version"), int) or data["version"] < 1:
        errors.append(f"{path}: invalid bom version")
    meta = data.get("metadata") or {}
    root = meta.get("component") or {}
    if not root.get("name") or not root.get("version"):
        errors.append(f"{path}: metadata.component must include name and version")
    components = data.get("components")
    if not isinstance(components, list) or not components:
        return errors + [f"{path}: components must be a non-empty array"]

    refs: set[str] = set()
    all_purls: list[str] = []
    for comp in components:
        for key in ("type", "name", "version"):
            if not comp.get(key):
                errors.append(f"{path}: component missing {key}")
        ref = comp.get("bom-ref")
        if not ref:
            ref = comp.get("purl") or f"item-{comp.get('name')}@{comp.get('version')}"
            comp["bom-ref"] = ref
        if ref in refs:
            errors.append(f"{path}: duplicate bom-ref {ref}")
        refs.add(ref)
        purl = comp.get("purl")
        if purl:
            all_purls.append(purl)
            if not purl.startswith((
                "pkg:golang/",
                "pkg:cargo/",
                "pkg:github/",
                "pkg:oci/",
                "pkg:deb/",
                "pkg:rpm/",
                "pkg:apk/",
                "pkg:pypi/",
                "pkg:npm/",
                "pkg:gem/",
                "pkg:hex/",
                "pkg:maven/",
                "pkg:nuget/",
                "pkg:composer/",
            )):
                errors.append(f"{path}: unsupported purl scheme {purl}")
    for prefix in require_prefixes:
        if not any(purl.startswith(prefix) for purl in all_purls):
            errors.append(f"{path}: missing component with purl prefix {prefix}")
    for dep in data.get("dependencies", []):
        if dep.get("ref") not in refs:
            errors.append(f"{path}: dependency ref {dep.get('ref')!r} is not a component")
    return errors


def write_json(path: pathlib.Path, doc: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, indent=2, sort_keys=False) + "\n")


def cmd_all(args: argparse.Namespace) -> int:
    out = pathlib.Path(args.out).resolve()
    go_doc = build_go_sbom(pathlib.Path(args.go_module).resolve(), out / ".go.cdx.json", args.name, args.version)
    rust_doc = build_rust_sbom(pathlib.Path(args.manifest).resolve(), out / ".rust.cdx.json", args.name, args.version)
    go_path = out / "mohawk-fabric-go.cdx.json"
    rust_path = out / "mohawk-fabric-rust.cdx.json"
    merged_path = out / "mohawk-fabric-core.cdx.json"
    write_json(go_path, go_doc)
    write_json(rust_path, rust_doc)
    write_json(merged_path, merge_sbom(go_doc, rust_doc, args.name, args.version))

    requirements = list(args.require_purl_prefix)
    go_prefix = "pkg:golang/mohawk-fabric/control-plane@"
    rust_prefix = "pkg:cargo/ghostlink-core@"
    if requirements:
        go_prefix = rust_prefix = None
    errors: list[str] = []
    if go_prefix:
        errors.extend(validate_cdx(go_path, [go_prefix]))
    else:
        errors.extend(validate_cdx(go_path, requirements))
    if rust_prefix:
        errors.extend(validate_cdx(rust_path, [rust_prefix]))
    else:
        errors.extend(validate_cdx(rust_path, requirements))
    errors.extend(validate_cdx(merged_path, [go_prefix, rust_prefix] if go_prefix else requirements))

    for path in (go_path, rust_path, merged_path):
        doc = json.loads(path.read_text())
        print(f"sbom: {path} ({len(doc['components'])} components)")
    if errors:
        for error in errors:
            print(f"ERROR: {error}", file=sys.stderr)
        return 1
    print(f"sbom: check ok ({len(list(out.glob('*.cdx.json')))} files)")
    return 0


def cmd_go(args: argparse.Namespace) -> int:
    out = pathlib.Path(args.out)
    module_dir = pathlib.Path(args.module_dir).resolve()
    doc = build_go_sbom(module_dir, out, args.name, args.version)
    write_json(out, doc)
    errors = validate_cdx(out, args.require_purl_prefix)
    if errors:
        for error in errors:
            print(f"ERROR: {error}", file=sys.stderr)
        return 1
    print(f"sbom: {out} ({len(doc['components'])} components)")
    return 0


def cmd_rust(args: argparse.Namespace) -> int:
    out = pathlib.Path(args.out)
    manifest = pathlib.Path(args.manifest).resolve()
    doc = build_rust_sbom(manifest, out, args.name, args.version)
    write_json(out, doc)
    errors = validate_cdx(out, args.require_purl_prefix)
    if errors:
        for error in errors:
            print(f"ERROR: {error}", file=sys.stderr)
        return 1
    print(f"sbom: {out} ({len(doc['components'])} components)")
    return 0


def cmd_binary(args: argparse.Namespace) -> int:
    out = pathlib.Path(args.out)
    module_dir = pathlib.Path(args.module_dir).resolve()
    binaries: dict[str, str] = {}
    for item in args.binary or ["mohawk-control-plane:.", "mohawk-gateway:./cmd/gateway"]:
        filename, _, pkg = item.partition(":")
        if not filename or not pkg:
            raise SbomError(f"--binary expects NAME:PACKAGE, got {item!r}")
        binaries[filename] = pkg
    doc = build_binary_sbom(module_dir, binaries, out, args.name, args.version)
    write_json(out, doc)
    errors = validate_cdx(out, args.require_purl_prefix or ["pkg:golang/"])
    if errors:
        for error in errors:
            print(f"ERROR: {error}", file=sys.stderr)
        return 1
    toolchain = next(
        (
            p["value"]
            for p in doc["metadata"]["component"].get("properties") or []
            if p.get("name") == "mohawk:goToolchain"
        ),
        "",
    )
    print(f"sbom: {out} ({len(doc['components'])} components, {len(binaries)} binaries, toolchain {toolchain})")
    return 0


def cmd_image(args: argparse.Namespace) -> int:
    out = pathlib.Path(args.out)
    doc = build_image_sbom(args.image, out, args.name, args.version)
    write_json(out, doc)
    errors = validate_image_cdx(out, args.require_purl_prefix)
    if errors:
        for error in errors:
            print(f"ERROR: {error}", file=sys.stderr)
        return 1
    print(f"sbom: {out} ({len(doc['components'])} components, image {args.image})")
    return 0


def cmd_check(args: argparse.Namespace) -> int:
    directory = pathlib.Path(args.dir)
    files = sorted(directory.glob("*.cdx.json"))
    if not files:
        print(f"ERROR: no *.cdx.json files in {directory}", file=sys.stderr)
        return 1
    errors: list[str] = []
    total = 0
    ok_files = 0
    for path in files:
        try:
            doc = json.loads(path.read_text())
        except Exception as exc:
            errors.append(f"{path}: invalid JSON: {exc}")
            continue
        file_errors = validate_cdx(path, args.require_purl_prefix)
        if file_errors:
            errors.extend(file_errors)
            continue
        ok_files += 1
        total += len(doc.get("components", []))
        print(f"sbom check: {path} ok ({len(doc.get('components', []))} components)")
    if errors:
        for error in errors:
            print(f"ERROR: {error}", file=sys.stderr)
        print(f"sbom check: FAILED ({len(errors)} error(s) in {ok_files}/{len(files)} files)", file=sys.stderr)
        return 1
    print(f"sbom check: ok ({len(files)} files, {total} components)")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)

    def add_common(p: argparse.ArgumentParser) -> None:
        p.add_argument("--out", required=True, help="output SBOM JSON path")
        p.add_argument("--name", default="mohawk-fabric-core", help="root component name")
        p.add_argument("--version", default="0.1.0", help="root component version")
        p.add_argument(
            "--require-purl-prefix",
            action="append",
            default=[],
            help="require at least one component with this purl prefix (repeatable)",
        )

    p_all = sub.add_parser("all", help="generate merged Go+Rust core SBOM")
    add_common(p_all)
    p_all.add_argument("--go-module", default="control-plane", help="Go module directory (default: control-plane)")
    p_all.add_argument("--manifest", default="Cargo.toml", help="Rust workspace manifest (default: Cargo.toml)")
    p_all.set_defaults(func=cmd_all)

    p_go = sub.add_parser("go", help="generate a Go SBOM")
    add_common(p_go)
    p_go.add_argument("--module-dir", default="control-plane")
    p_go.set_defaults(func=cmd_go)

    p_rust = sub.add_parser("rust", help="generate a Rust SBOM")
    add_common(p_rust)
    p_rust.add_argument("--manifest", default="Cargo.toml")
    p_rust.set_defaults(func=cmd_rust)

    p_binary = sub.add_parser(
        "binary",
        help="build Go binaries and emit a CycloneDX SBOM with hashes and build info",
    )
    add_common(p_binary)
    p_binary.add_argument("--module-dir", default="control-plane")
    p_binary.add_argument(
        "--binary",
        action="append",
        default=[],
        metavar="NAME:PACKAGE",
        help="binary to build and record (repeatable); defaults to "
        "mohawk-control-plane:. and mohawk-gateway:./cmd/gateway",
    )
    p_binary.set_defaults(func=cmd_binary)

    p_image = sub.add_parser("image", help="generate an image SBOM with pinned syft")
    add_common(p_image)
    p_image.add_argument("--image", required=True, help="local image reference (e.g. repo:tag)")
    p_image.set_defaults(func=cmd_image)

    p_check = sub.add_parser("check", help="validate CycloneDX SBOM files")
    p_check.add_argument("--dir", required=True)
    p_check.add_argument("--require-purl-prefix", action="append", default=[])
    p_check.set_defaults(func=cmd_check)
    return parser


def main() -> int:
    args = build_parser().parse_args()
    try:
        return args.func(args)
    except SbomError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
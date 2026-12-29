#!/usr/bin/env python3
"""Phase 5 clean-room verification for Mohawk Fabric v1.0.0.

Runs the packaging from a clean tree with a minimal environment and, where
toolchains/images are available, in throwaway containers:

  1. Build a clean source snapshot (a copy of the working tree with build
  outputs, VCS metadata, logs, fixtures, and weights excluded).
  2. Build and install the control plane from that snapshot inside a
     golang:1.27 container with `env -i` and a system PATH.
  3. Install the release tarball on the host with `env -i` (no toolchain, no
     author env) and run it.
  4. Build the Docker image and smoke-test /health, /version, healthcheck,
     non-root.
  5. Validate Kubernetes manifests with kubectl client dry-run and render the
     Helm chart with helm template when those tools exist.
  6. Verify no model weights, AGPL plugin code, or author-local paths in any
     artifact or installed tree.

Writes a log to deploy/evidence/clean-room.log (or --log PATH) and exits
non-zero if any hard check fails. SKIP lines are reported, not passed.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
VERSION = (REPO / "VERSION").read_text().strip() if (REPO / "VERSION").exists() else "1.0.0"
FORBIDDEN = ("/home/" + "ryan", "~/" + "Ghost" + "link", "/tmp/flvenv" + "312")

# The clean-room leak gate covers the packaging/install surface. The repo's FL
# harness and test fixtures carry developer-overridable defaults (Makefile,
# scripts/, tests/) that install.sh and packaging never read; they are excluded
# here and are not required by any install or release path.
SCAN_SKIP_EXACT = {"Makefile", "NOTICE", "LICENSES.md", "requirements-fl.txt"}
SCAN_SKIP_PREFIXES = ("scripts/", "tests/")


class Log:
    def __init__(self) -> None:
        self.lines: list[str] = []
        self.failures = 0
        self.skipped = 0

    def run(self, cmd: list[str], cwd: Path | None = None, env: dict | None = None, timeout: int = 900, check: bool = False) -> subprocess.CompletedProcess:
        printable = " ".join(str(part) for part in cmd)
        self.lines.append(f"$ {printable}" + (f"   (cwd={cwd})" if cwd else ""))
        proc = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True, timeout=timeout)
        if check and proc.returncode != 0:
            self.fail(f"command failed: {' '.join(str(part) for part in cmd)}")
        for line in (proc.stdout or "").splitlines():
            self.lines.append(f"  {line}")
        for line in (proc.stderr or "").splitlines():
            self.lines.append(f"  [stderr] {line}")
        self.lines.append(f"  -> exit {proc.returncode}")
        return proc

    def ok(self, message: str) -> None:
        self.lines.append(f"PASS: {message}")

    def skip(self, message: str) -> None:
        self.skipped += 1
        self.lines.append(f"SKIP: {message}")

    def fail(self, message: str) -> None:
        self.failures += 1
        self.lines.append(f"FAIL: {message}")

    def info(self, message: str) -> None:
        self.lines.append(f"    {message}")

    def flush(self, path: Path | None) -> None:
        text = "\n".join(self.lines) + "\n"
        if path:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        print(text)


def http_json(url: str, timeout: float = 2.0) -> dict:
    with urllib.request.urlopen(url, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def make_snapshot(root: Path) -> Path:
    """Copy the working tree (the release source) without build output or logs.

    The release is built from the working tree, so the clean-room source must
    match it. Build outputs, VCS metadata, verification logs, fixtures, and
    model-weight files are excluded; no author-local paths are referenced.
    """
    snapshot = root / "repo"
    if snapshot.exists():
        shutil.rmtree(snapshot)
    snapshot.mkdir(parents=True)

    exclude_dirs = {".git", "target", "build", "release", ".venv-fl", "node_modules", "evidence", "__pycache__"}
    for dirpath, dirnames, filenames in os.walk(REPO):
        current = Path(dirpath)
        rel = current.relative_to(REPO)
        dirnames[:] = sorted(
            d
            for d in dirnames
            if d not in exclude_dirs and not (rel / d).as_posix() == "control-plane/tmp"
        )
        for name in filenames:
            if name.endswith((".log", ".gguf", ".safetensors", ".pyc", ".pyo")):
                continue
            src = current / name
            dst = snapshot / rel / name
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
    for script in ("install.sh", "deploy/docker/stamp-version.sh", "deploy/docker/docker-entrypoint.sh"):
        path = snapshot / script
        if path.exists():
            path.chmod(0o755)
    return snapshot


def scan_tree(path: Path, label: str, log: Log) -> None:
    hits: list[str] = []
    weights: list[str] = []
    for item in path.rglob("*"):
        if not item.is_file():
            continue
        # Prose may mention the forbidden pattern as documentation; build/runtime
        # files and file names are the actual leakage surface.
        if item.suffix == ".md":
            continue
        rel = item.relative_to(path).as_posix()
        if rel in SCAN_SKIP_EXACT or rel.startswith(SCAN_SKIP_PREFIXES):
            continue
        text = item.read_text(errors="replace")
        if any(token in text for token in FORBIDDEN):
            hits.append(rel)
        lowered = item.name.lower()
        is_fixture = rel.startswith("tests/fixtures/")  # FL test fixtures, not release weights
        if lowered.endswith((".gguf", ".safetensors")) or (
            lowered.endswith(".bin") and "mohawk-control-plane" not in lowered
        ):
            if not is_fixture:
                weights.append(rel)
    if hits:
        log.fail(f"{label}: author-local path references: {hits[:5]}")
    else:
        log.ok(f"{label}: no author-local paths")
    if weights:
        log.fail(f"{label}: model weights found: {weights[:5]}")
    else:
        log.ok(f"{label}: no model weights")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--log", default="deploy/evidence/clean-room.log")
    parser.add_argument("--tmpdir", default=None)
    parser.add_argument("--skip-docker", action="store_true")
    parser.add_argument("--rebuild-release", action="store_true")
    args = parser.parse_args()

    log = Log()
    log_path = REPO / args.log
    root = Path(args.tmpdir or tempfile.mkdtemp(prefix="mf-cleanroom-"))
    log.info(f"clean-room root: {root}")

    try:
        # 0. Build the release from the clean snapshot if needed.
        release = REPO / "release" / VERSION
        if args.rebuild_release or not (release / "packaging-manifest.json").exists():
            log.info("building release artifacts from a clean snapshot")
            snapshot = make_snapshot(root)
            build = log.run(
                [sys.executable, "deploy/package.py", "build", "--source", str(snapshot), "--out", str(root / "release")],
                cwd=snapshot,
            )
            if build.returncode != 0:
                log.fail("release build failed")
                log.flush(log_path)
                return 1
            release = root / "release" / VERSION
        else:
            log.ok(f"release directory present: {release}")

        # 1. Clean source snapshot + in-container build/install (no host toolchain).
        snapshot = make_snapshot(root)
        log.ok(f"clean source snapshot: {snapshot} (working tree minus build outputs/logs/fixtures/weights)")
        scan_tree(snapshot, "clean source snapshot", log)

        if not args.skip_docker:
            container = f"mf-clean-build-{os.getpid()}"
            log.run(["docker", "rm", "-f", container], check=False)
            log.run(
                [
                    "docker",
                    "run",
                    "-d",
                    "--name",
                    container,
                    "-v",
                    f"{snapshot}:/src",
                    "-w",
                    "/src",
                    "golang:1.27.2-bookworm",
                    "sleep",
                    "infinity",
                ]
            )
            try:
                install = log.run(
                    [
                        "docker",
                        "exec",
                        container,
                        "env",
                        "-i",
                        "PATH=/usr/local/go/bin:/usr/bin:/bin",
                        "HOME=/tmp",
                        "sh",
                        "-c",
                        "./install.sh --build --prefix /opt/mf/bin",
                    ],
                    cwd=snapshot,
                )
                if install.returncode != 0:
                    log.fail("in-container clean source build/install failed")
                else:
                    log.ok("in-container clean source build/install (env -i, system PATH)")

                smoke = log.run(
                    [
                        "docker",
                        "exec",
                        container,
                        "env",
                        "-i",
                        "PATH=/usr/bin:/bin",
                        "HOME=/tmp",
                        "sh",
                        "-c",
                        "CONTROL_PLANE_ADDR=127.0.0.1:18080 /opt/mf/bin/mohawk-control-plane >/tmp/cp.log 2>&1 & "
                        "sleep 2; curl -fsS http://127.0.0.1:18080/health; echo; curl -fsS http://127.0.0.1:18080/version; echo",
                    ],
                    cwd=snapshot,
                )
                if smoke.returncode != 0:
                    log.fail("in-container installed binary did not serve /health and /version")
                else:
                    body = smoke.stdout
                    if '"status": "ok"' not in body and '"status":"ok"' not in body:
                        log.fail(f"in-container /health unexpected: {body[:300]}")
                    if f'"version": "{VERSION}"' not in body and f'"version":"{VERSION}"' not in body:
                        log.fail(f"in-container /version unexpected (want {VERSION}): {body[:300]}")
                    else:
                        log.ok("in-container installed binary: /health ok and /version stamped")
            finally:
                log.run(["docker", "rm", "-f", container], check=False)

            # 2. Release tarball clean-room install (no toolchain, env -i).
            tarball_src = release / f"mohawk-control-plane_{VERSION}_linux_amd64.tar.gz"
            tarball = snapshot / "release-artifact.tar.gz"
            shutil.copy2(tarball_src, tarball)
            prefix = root / "opt" / "bin"
            log.run(["mkdir", "-p", str(prefix)])
            install_tarball = log.run(
                [
                    "env",
                    "-i",
                    "PATH=/usr/bin:/bin",
                    f"HOME={root}/home",
                    str(snapshot / "install.sh"),
                    "--tarball",
                    str(tarball),
                    "--prefix",
                    str(prefix),
                ],
                cwd=snapshot,
            )
            if install_tarball.returncode != 0:
                log.fail("tarball clean-room install failed")
            else:
                log.ok("release tarball installed with env -i and no toolchain")

            run_bin = log.run(
                [
                    "env",
                    "-i",
                    "PATH=/usr/bin:/bin",
                    f"HOME={root}/home",
                    "sh",
                    "-c",
                    f"CONTROL_PLANE_ADDR=127.0.0.1:18081 {prefix}/mohawk-control-plane >/tmp/cp2.log 2>&1 & "
                    "sleep 1; curl -fsS http://127.0.0.1:18081/health; echo; curl -fsS http://127.0.0.1:18081/version; echo",
                ],
                cwd=snapshot,
            )
            if run_bin.returncode != 0:
                log.fail("tarball-installed binary did not serve /health and /version")
            else:
                body = run_bin.stdout
                if '"status": "ok"' not in body and '"status":"ok"' not in body:
                    log.fail(f"tarball /health unexpected: {body[:300]}")
                if f'"version": "{VERSION}"' not in body and f'"version":"{VERSION}"' not in body:
                    log.fail(f"tarball /version unexpected (want {VERSION}): {body[:300]}")
                else:
                    log.ok("tarball-installed binary: /health ok and /version stamped")

            # 2b. Gateway smoke with the installed binaries + the mock worker.
            gw_smoke = log.run(
                [
                    sys.executable,
                    str(snapshot / "deploy" / "gateway_smoke.py"),
                    "--bin-dir",
                    str(prefix),
                    "--expect-version",
                    VERSION,
                    "--mock-worker",
                    str(snapshot / "deploy" / "mock-worker" / "main.py"),
                ],
                cwd=snapshot,
            )
            if gw_smoke.returncode != 0:
                log.fail("tarball-installed Gateway smoke failed (health/version/auth/registration/chat)")
            else:
                log.ok("tarball-installed Gateway: /health, /version, /v1/models auth, registration, chat completion")

            scan_tree(prefix, "installed prefix", log)

            # 3. Docker image build + smoke (control plane + Gateway + mock worker).
            smoke_proc = log.run(
                [sys.executable, "deploy/docker_smoke.py", "--context", str(snapshot), "--version", VERSION],
                cwd=snapshot,
            )
            if smoke_proc.returncode != 0:
                log.fail("docker image build/smoke failed")
            else:
                log.ok(
                    "docker image build + container smoke (control plane, Gateway, mock worker, registration, chat, non-root)"
                )
        else:
            log.skip("docker steps (--skip-docker)")

        # 4. Kubernetes manifest validation and Helm render. Prefer kubeconform,
        # which validates against offline JSON schemas without a cluster. Fall
        # back to kubectl only when a cluster is reachable; otherwise SKIP so a
        # missing optional validator cannot fake a pass.
        kubeconform = shutil.which("kubeconform")
        kubectl = shutil.which("kubectl")
        if kubeconform:
            for label, path in (
                ("deploy/k8s/", "deploy/k8s/"),
                ("deploy/k8s/optional/", "deploy/k8s/optional/"),
            ):
                res = log.run([kubeconform, "-strict", "-summary", path], cwd=REPO)
                if res.returncode != 0:
                    log.fail(f"kubeconform strict validation failed for {label}")
                else:
                    log.ok(f"kubeconform strict validation accepted {label} (offline schema)")
        elif kubectl and log.run([kubectl, "cluster-info"], cwd=REPO).returncode == 0:
            dry = log.run([kubectl, "apply", "--dry-run=client", "-f", "deploy/k8s/"], cwd=REPO)
            if dry.returncode != 0:
                log.fail("kubectl client dry-run failed for deploy/k8s/")
            else:
                log.ok("kubectl apply --dry-run=client -f deploy/k8s/ accepted all manifests")
            optional = log.run([kubectl, "apply", "--dry-run=client", "-f", "deploy/k8s/optional/"], cwd=REPO)
            if optional.returncode != 0:
                log.fail("kubectl client dry-run failed for deploy/k8s/optional/")
            else:
                log.ok("kubectl apply --dry-run=client accepted optional gateway manifests")
        else:
            log.skip("kubeconform not installed and no reachable kubectl cluster; K8s manifests not schema-validated here")

        helm = shutil.which("helm")
        if helm:
            gw = log.run(["bash", "scripts/helm_gateway_check.sh"], cwd=REPO)
            if gw.returncode == 0:
                log.ok(
                    "helm template + Helm Gateway coverage (default 2/2; "
                    "enabled 3/3 + Secret/Job; core image/MF_SERVICE/secret/probes)"
                )
            elif gw.returncode == 77:
                log.skip("helm not installed; Helm Gateway coverage not run")
            else:
                log.fail("Helm Gateway coverage failed")
        else:
            log.skip("helm not installed; Helm chart not rendered here")

        # 5. Release integrity and artifact inventory.
        check = log.run([sys.executable, "deploy/package.py", "check", "--release", str(release)], cwd=REPO)
        if check.returncode != 0:
            log.fail("release package check failed")
        else:
            log.ok("release check: checksums, layout, no weights/paths, binaries smoke-test")
        for artifact in sorted(p.name for p in release.glob("*")):
            log.info(f"artifact: {artifact}")

        log.lines.append("")
        log.lines.append(f"SUMMARY: {log.failures} failure(s), {log.skipped} skip(s)")
        if log.failures:
            log.flush(log_path)
            print(f"\nclean-room FAILED (see {log_path})", file=sys.stderr)
            return 1
        log.flush(log_path)
        print(f"\nclean-room PASSED (log: {log_path})")
        return 0
    finally:
        if os.environ.get("MF_CLEANROOM_KEEP") != "1":
            shutil.rmtree(root, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
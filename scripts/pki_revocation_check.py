#!/usr/bin/env python3
"""CRL/OCSP/internal-CA configuration and CI checks for Mohawk Fabric.

Scope: configuration/CI checks only -- not a full PKI and not a network
revocation service. The lab PKI has no CRL/OCSP server, so the available lab
control is removal-from-trust plus reissue (docs/SECURITY_ROTATION.md §4/§7).
This script enforces that the repository never claims revocation checking
without the material to back it, and that any CRL it references is real,
current, and issued by a CA that exists in the scan root.

Checks
------
1. Committed private keys / key-material files (``.key``, ``.p12``, ``.pfx``,
   ``.jks``, ``.keystore``, or PEM private-key bodies) are failures.
2. CRL references (``crl_file``/``crl_path``/``crl_location`` or a ``*.crl``
   token) must resolve to a file that parses as a CRL, whose issuer matches the
   CA in the scan root (``ca.crt`` when present), whose ``nextUpdate`` is in
   the future, and whose ``lastUpdate`` is within ``--max-crl-age-days``.
3. OCSP URLs: ``http://`` is a failure (cleartext); ``https://`` is reported
   as an external responder that CI does not validate (no network/responder in
   scope).
4. Revocation-enable flags set to true without resolvable CRL/OCSP material
   are failures (a config that promises checking it cannot perform).
5. No references at all: PASS with an explicit statement that the lab PKI has
   no CRL/OCSP and that revocation is removal-from-trust + reissue.

Exit codes
----------
0  clean (including the documented "no CRL/OCSP configured" lab-PKI case)
1  at least one failure
2  usage/tool error (missing openssl, unreadable tree, bad options) -- fail closed
"""

from __future__ import annotations

import argparse
import datetime as dt
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import pki_common as pc  # noqa: E402

DEFAULT_MAX_CRL_AGE_DAYS = 30
KEY_EXTENSIONS = {".key", ".p12", ".pfx", ".jks", ".keystore"}

CRL_FILE_RE = re.compile(r"(?i)\b(?:crl(?:_?file|_?path|_?location)?)\b[^\n]{0,80}?\.(?:crl|rsp)\b")
CRL_PATH_TOKEN_RE = re.compile(r"([^\s\"']*\.(?:crl|rsp))")
CRL_KEY_VALUE_RE = re.compile(
    r"(?i)^\s*(?:crl(?:_?file|_?path|_?location)?)\s*[:=]\s*['\"]?(?P<path>[^'\"]+)['\"]?\s*$"
)
OCSP_URL_RE = re.compile(r"(?i)ocsp[^\n]{0,120}?(https?://[^\s\"')]+)")
ENABLE_RE = re.compile(
    r"(?i)\b(?:require_?crl|enable_?crl|verify_?crl|crl_?checking|"
    r"ocsp_?checking|revocation_?checking)\b[^\n]{0,60}?"
    r"[:=]\s*(true|1|on|yes)\b"
)


class CheckError(RuntimeError):
    pass


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", default=".", help="repository/scan root (default: .)")
    parser.add_argument(
        "--no-git",
        action="store_true",
        help="scan all files under --root instead of git-tracked files (self-tests)",
    )
    parser.add_argument(
        "--max-crl-age-days",
        type=int,
        default=DEFAULT_MAX_CRL_AGE_DAYS,
        help=f"fail when a CRL lastUpdate is older than this (default: {DEFAULT_MAX_CRL_AGE_DAYS})",
    )
    parser.add_argument(
        "--self-test",
        action="store_true",
        help="run positive/negative self-tests with throwaway PKIs, then exit",
    )
    return parser.parse_args()


def tracked_files(root: Path, no_git: bool) -> list[Path]:
    if no_git:
        files: list[Path] = []
        for path in root.rglob("*"):
            if not path.is_file() or ".git" in path.parts:
                continue
            files.append(path)
        return sorted(files)
    proc = subprocess.run(
        ["git", "-C", str(root), "ls-files", "-z"],
        capture_output=True,
    )
    if proc.returncode != 0:
        raise CheckError(f"git ls-files failed in {root}: {proc.stderr.decode('utf-8', 'ignore')[:300]}")
    return [root / part.decode("utf-8") for part in proc.stdout.split(b"\0") if part]


def read_text(path: Path) -> str | None:
    try:
        data = path.read_bytes()
    except OSError:
        return None
    if b"\x00" in data[:4096]:
        return None  # binary
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None


def find_ca(root: Path) -> Path | None:
    for candidate in (root / "ca.crt", root / "security" / "certs" / "ca.crt"):
        if candidate.is_file():
            return candidate
    return None


def check_crl(crl: Path, ca: Path | None, max_age_days: int, now: dt.datetime) -> tuple[str | None, str | None]:
    """Return (error, info)."""
    if not crl.is_file():
        return f"CRL file does not exist: {crl}", None
    try:
        last, next_update = pc.crl_times(crl)
        issuer = pc.crl_issuer(crl)
    except pc.PkiError as exc:
        return f"not a valid CRL ({crl}): {exc}", None

    if next_update < now:
        return f"CRL expired: {crl} (nextUpdate={next_update.isoformat()})", None

    age_days = (now - last).total_seconds() / 86400.0
    if age_days > max_age_days:
        return (
            f"stale CRL: {crl} lastUpdate={last.isoformat()} "
            f"({age_days:.0f}d old, limit {max_age_days}d)",
            None,
        )

    if ca is not None and ca.is_file():
        try:
            ca_subject = pc.cert_subject(ca)
        except pc.PkiError:
            ca_subject = None
        if ca_subject is not None and ca_subject != issuer:
            return (
                f"CRL issuer does not match the CA in the scan root: {crl} "
                f"issuer={issuer} ca={ca_subject}",
                None,
            )

    return None, (
        f"CRL ok: {crl} lastUpdate={last.date()} nextUpdate={next_update.date()} "
        f"issuer={issuer[:80]}"
    )


def scan_root(
    root: Path,
    *,
    no_git: bool,
    max_crl_age_days: int,
) -> tuple[list[str], list[str]]:
    """Return (errors, infos)."""
    errors: list[str] = []
    infos: list[str] = []
    now = dt.datetime.now(dt.timezone.utc)
    ca = find_ca(root)

    try:
        files = tracked_files(root, no_git)
    except CheckError as exc:
        return [str(exc)], infos

    crl_refs: list[Path] = []
    ocsp_urls: list[str] = []
    enable_flags: list[tuple[Path, str]] = []
    key_hits: list[Path] = []

    self_path = Path(__file__).resolve()
    for path in files:
        if path.resolve() == self_path:
            # This file embeds CRL/OCSP example strings for its self-tests; scanning
            # it would flag the examples as configuration.
            continue
        if path.suffix.lower() in KEY_EXTENSIONS:
            key_hits.append(path)
            continue
        text = read_text(path)
        if text is None:
            continue
        if pc.is_private_key_file(path):
            key_hits.append(path)
            continue
        if path.suffix.lower() in {".md", ".markdown", ".rst", ".txt"}:
            # Prose is not configuration; do not let documentation examples
            # (e.g. "CRL references look like *.crl") fail the CI check.
            continue
        for number, line in enumerate(text.splitlines(), start=1):
            key_match = CRL_KEY_VALUE_RE.match(line)
            if key_match:
                raw = key_match.group("path").strip()
                candidate = Path(raw)
                if not candidate.is_absolute():
                    candidate = path.parent / candidate
                crl_refs.append(candidate.resolve() if candidate.exists() else candidate)
                if not candidate.exists():
                    errors.append(f"CRL reference missing: {path}:{number} -> {raw}")
                continue
            if CRL_FILE_RE.search(line):
                match = CRL_PATH_TOKEN_RE.search(line)
                if match:
                    raw = match.group(1)
                    candidate = Path(raw)
                    if not candidate.is_absolute():
                        candidate = path.parent / candidate
                    crl_refs.append(candidate.resolve() if candidate.exists() else candidate)
                    # Keep the reference even when missing so the error names it.
                    if not candidate.exists():
                        errors.append(f"CRL reference missing: {path}:{number} -> {raw}")
            for url in OCSP_URL_RE.findall(line):
                ocsp_urls.append(url)
            if ENABLE_RE.search(line):
                enable_flags.append((path, line.strip()[:160]))

    for path in dict.fromkeys(key_hits):
        errors.append(f"committed private key/key material: {path}")

    resolved_crls: set[Path] = set()
    for crl in crl_refs:
        if crl in resolved_crls:
            continue
        resolved_crls.add(crl)
        error, info = check_crl(crl, ca, max_crl_age_days, now)
        if error:
            errors.append(error)
        elif info:
            infos.append(info)

    for url in dict.fromkeys(ocsp_urls):
        if url.startswith("http://"):
            errors.append(f"cleartext OCSP URL (must be https): {url}")
        else:
            infos.append(f"OCSP responder (external, not validated by CI): {url}")

    if enable_flags and not crl_refs and not ocsp_urls:
        for path, snippet in enable_flags:
            errors.append(
                f"revocation checking enabled without CRL/OCSP material: {path}: {snippet}"
            )

    if not errors and not crl_refs and not ocsp_urls and not enable_flags:
        infos.append(
            "no CRL/OCSP/revocation configuration found; the lab PKI has no revocation "
            "service, so revocation = remove trust and reissue "
            "(docs/SECURITY_ROTATION.md §4/§7)"
        )

    return errors, infos


def print_report(errors: list[str], infos: list[str]) -> None:
    for info in infos:
        print(f"  INFO {info}")
    for error in errors:
        print(f"  FAIL {error}", file=sys.stderr)


def self_test() -> int:
    failures: list[str] = []

    def check(name: str, condition: bool, detail: str = "") -> None:
        if condition:
            print(f"self-test PASS: {name}")
        else:
            failures.append(name)
            print(f"self-test FAIL: {name} {detail}")

    def case(name: str, setup, expect_error: bool, max_age: int = DEFAULT_MAX_CRL_AGE_DAYS) -> None:
        with tempfile.TemporaryDirectory(prefix="mf-pki-") as tmp:
            root = Path(tmp)
            setup(root)
            errors, _ = scan_root(root, no_git=True, max_crl_age_days=max_age)
            check(
                name,
                bool(errors) == expect_error,
                "" if expect_error else "; ".join(errors),
            )
            if expect_error and not errors:
                failures.append(name)

    def write(path: Path, text: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def clean(root: Path) -> None:
        write(root / "config.yaml", "gateway:\n  listen: :8000\n")

    def drop_keys(pki: dict[str, Path]) -> None:
        """Keep public material only; private keys are the thing under test."""
        pki["ca_key"].unlink(missing_ok=True)
        pki["leaf_key"].unlink(missing_ok=True)

    def with_valid_crl(root: Path) -> None:
        pki = pc.make_pki(root / "pki", leaf_days=90, make_crl=True)
        drop_keys(pki)
        write(root / "tls.yaml", f"tls:\n  ca: {pki['ca_cert']}\n  crl_file: {pki['crl']}\n")

    def with_missing_crl(root: Path) -> None:
        write(root / "tls.yaml", "tls:\n  crl_file: ./does-not-exist.crl\n")

    def with_stale_crl(root: Path) -> None:
        pki = pc.make_pki(root / "pki", leaf_days=90, make_crl=True, stale_crl=True)
        drop_keys(pki)
        write(root / "tls.yaml", f"tls:\n  crl_file: {pki['crl']}\n")

    def with_invalid_crl(root: Path) -> None:
        write(root / "pki" / "crl.crl", "not a crl\n")
        write(root / "tls.yaml", "tls:\n  crl_file: ./pki/crl.crl\n")

    def with_http_ocsp(root: Path) -> None:
        write(root / "tls.yaml", "tls:\n  ocsp: http://ocsp.example.internal\n")

    def with_https_ocsp(root: Path) -> None:
        write(root / "tls.yaml", "tls:\n  ocsp: https://ocsp.example.internal\n")

    def with_enable_flag(root: Path) -> None:
        write(root / "tls.yaml", "tls:\n  require_crl: true\n")

    def with_key(root: Path) -> None:
        pki = pc.make_pki(root / "pki", leaf_days=90)
        (root / "gateway.key").write_bytes(pki["ca_key"].read_bytes())

    def with_wrong_ca_crl(root: Path) -> None:
        first = pc.make_pki(root / "first", leaf_days=90, make_crl=True)
        second = pc.make_pki(
            root / "second", leaf_days=90, make_crl=True, ca_cn="Other Test CA"
        )
        drop_keys(first)
        drop_keys(second)
        (root / "ca.crt").write_bytes(first["ca_cert"].read_bytes())
        write(root / "tls.yaml", f"tls:\n  crl_file: {second['crl']}\n")

    case("clean config with no revocation settings passes", clean, expect_error=False)
    case("valid CRL from the scan-root CA passes", with_valid_crl, expect_error=False)
    case("missing CRL file fails", with_missing_crl, expect_error=True)
    case("stale CRL (lastUpdate 2000) fails", with_stale_crl, expect_error=True, max_age=30)
    case("non-CRL file named .pem fails", with_invalid_crl, expect_error=True)
    case("cleartext http OCSP fails", with_http_ocsp, expect_error=True)
    case("https OCSP is reported but does not fail", with_https_ocsp, expect_error=False)
    case("enable flag without material fails", with_enable_flag, expect_error=True)
    case("committed private key fails", with_key, expect_error=True)
    case("CRL from a different CA fails", with_wrong_ca_crl, expect_error=True)

    # Exit-code mapping through the CLI.
    with tempfile.TemporaryDirectory(prefix="mf-pki-cli-") as tmp:
        root = Path(tmp)
        clean(root)
        proc = subprocess.run(
            [sys.executable, str(Path(__file__).resolve()), "--root", str(root), "--no-git"],
            capture_output=True,
            text=True,
            check=False,
        )
        check("CLI exits 0 on a clean tree", proc.returncode == 0, proc.stderr[-300:])

        with_missing_crl(root)
        proc = subprocess.run(
            [sys.executable, str(Path(__file__).resolve()), "--root", str(root), "--no-git"],
            capture_output=True,
            text=True,
            check=False,
        )
        check("CLI exits 1 when a check fails", proc.returncode == 1, proc.stderr[-300:])

    if failures:
        print(f"\nself-test: {len(failures)} check(s) failed", file=sys.stderr)
        return 1
    print("self-test PASS: CRL/OCSP/CA config checks detect and reject bad configuration")
    return 0


def main() -> int:
    args = parse_args()
    if args.self_test:
        try:
            return self_test()
        except pc.PkiError as exc:
            print(f"pki-revocation self-test error: {exc}", file=sys.stderr)
            return 2

    root = Path(args.root).resolve()
    if not root.is_dir():
        print(f"pki-revocation: ERROR: not a directory: {root}", file=sys.stderr)
        return 2

    try:
        errors, infos = scan_root(root, no_git=args.no_git, max_crl_age_days=args.max_crl_age_days)
    except pc.PkiError as exc:
        print(f"pki-revocation: ERROR: {exc}", file=sys.stderr)
        return 2

    print(f"pki-revocation: root={root} max_crl_age={args.max_crl_age_days}d")
    print_report(errors, infos)
    if errors:
        print(f"pki-revocation: FAIL ({len(errors)} problem(s))", file=sys.stderr)
        return 1
    print("pki-revocation: PASS (no revocation configuration or all referenced CRLs valid)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
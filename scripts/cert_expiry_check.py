#!/usr/bin/env python3
"""Certificate expiry gate for Mohawk Fabric lab/CI PKI.

Scans certificate files (no private keys) under the given paths and fails if any
certificate is already expired or expires within ``--threshold-days``. When a CA
certificate is present alongside the leaves (or passed with ``--ca``), chains
are verified with ``openssl verify`` so an untrusted/wrong-CA certificate is
also a failure.

This is a monitoring/configuration check, not a full PKI: it does not issue,
renew, or revoke anything, and it does not contact OCSP/CRL servers. Production
CA/HSM governance and revocation remain out of scope (docs/SECURITY_ROTATION.md
§4/§7).

Certificates are public; the script prints subject/issuer/NotAfter only and
never prints private key material. Files that contain a private key are skipped
(with a notice) because key material is handled by
``scripts/pki_revocation_check.py`` and the secret-scan gate.

Exit codes
----------
0  every certificate is valid beyond the threshold and chains verify
1  at least one expired/expiring certificate or chain verification failure
2  usage/tool error (missing openssl, missing path, unreadable/non-certificate
   file) -- fail closed
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
import tempfile
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import pki_common as pc  # noqa: E402

CERT_SUFFIXES = {".crt", ".cer", ".pem"}
DEFAULT_PATHS = ["security/certs", "build/security/certs"]
DEFAULT_THRESHOLD_DAYS = 30


class CheckError(RuntimeError):
    pass


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--paths",
        nargs="+",
        default=DEFAULT_PATHS,
        help=f"files or directories to scan (default: {' '.join(DEFAULT_PATHS)})",
    )
    parser.add_argument(
        "--threshold-days",
        type=int,
        default=DEFAULT_THRESHOLD_DAYS,
        help=f"fail if a certificate expires within this many days (default: {DEFAULT_THRESHOLD_DAYS})",
    )
    parser.add_argument("--ca", help="CA certificate to verify against (default: ca.crt next to the leaves)")
    parser.add_argument("--json", help="write a JSON summary to this path")
    parser.add_argument(
        "--self-test",
        action="store_true",
        help="run positive/negative self-tests with throwaway PKIs, then exit",
    )
    return parser.parse_args()


def is_private_key(path: Path) -> bool:
    return pc.is_private_key_file(path)


def collect_certificates(
    paths: list[str], default_paths: tuple[str, ...] = tuple(DEFAULT_PATHS)
) -> list[Path]:
    found: list[Path] = []
    for raw in paths:
        path = Path(raw)
        if not path.exists():
            # Defaults are optional lab PKI locations; an explicitly passed
            # missing path is a usage error (fail closed).
            if raw in default_paths:
                print(f"skip (not present, default path): {path}")
                continue
            raise CheckError(f"path does not exist: {path}")
        if path.is_file():
            candidates = [path]
        else:
            candidates = sorted(
                p
                for p in path.rglob("*")
                if p.is_file()
                and p.suffix.lower() in CERT_SUFFIXES
                and not p.name.startswith(".")
            )
        for candidate in candidates:
            if is_private_key(candidate):
                print(f"skip (private key, not a certificate): {candidate}")
                continue
            try:
                text = candidate.read_text(encoding="utf-8", errors="ignore")
            except OSError as exc:
                raise CheckError(f"cannot read {candidate}: {exc}") from exc
            if "BEGIN CERTIFICATE" not in text:
                raise CheckError(
                    f"not a PEM certificate (no BEGIN CERTIFICATE): {candidate}"
                )
            found.append(candidate)
    # De-duplicate while preserving order.
    seen: set[Path] = set()
    unique: list[Path] = []
    for item in found:
        resolved = item.resolve()
        if resolved not in seen:
            seen.add(resolved)
            unique.append(item)
    return unique


def evaluate_certificate(
    cert: Path, ca: Path | None, now: dt.datetime, threshold_days: int
) -> dict[str, Any]:
    end = pc.cert_end_date(cert)
    days = (end - now).total_seconds() / 86400.0
    if days < 0:
        status = "EXPIRED"
    elif days < float(threshold_days):
        status = "EXPIRING"
    else:
        status = "OK"

    entry: dict[str, Any] = {
        "file": str(cert),
        "subject": pc.cert_subject(cert),
        "issuer": pc.cert_issuer(cert),
        "not_after": end.isoformat(),
        "days_remaining": round(days, 1),
        "status": status,
        "chain_ok": None,
        "chain_error": None,
    }

    if ca is not None:
        ok, message = pc.verify_chain(ca, cert)
        entry["chain_ok"] = ok
        entry["chain_error"] = None if ok else message.splitlines()[0][:300]
        if not ok:
            entry["status"] = "CHAIN_INVALID"
    return entry


def resolve_ca(cert: Path, explicit: str | None) -> Path | None:
    if explicit:
        ca = Path(explicit)
        if not ca.is_file():
            raise CheckError(f"--ca does not exist: {ca}")
        return ca
    sibling = cert.parent / "ca.crt"
    if sibling.is_file():
        return sibling
    return None


def run_check(
    paths: list[str], threshold_days: int, ca_override: str | None
) -> tuple[list[dict[str, Any]], list[str]]:
    now = dt.datetime.now(dt.timezone.utc)
    try:
        certificates = collect_certificates(paths)
    except CheckError as exc:
        if all(p in DEFAULT_PATHS for p in paths) and not any(
            Path(p).exists() for p in paths
        ):
            raise CheckError(
                "no certificates found to monitor (default lab PKI paths not present)"
            ) from exc
        raise
    if not certificates:
        raise CheckError("no certificate files found to monitor")
    entries: list[dict[str, Any]] = []
    errors: list[str] = []

    for cert in certificates:
        ca = resolve_ca(cert, ca_override)
        entry = evaluate_certificate(cert, ca, now, threshold_days)
        entries.append(entry)
        if entry["status"] in {"EXPIRED", "EXPIRING", "CHAIN_INVALID"}:
            errors.append(
                f"{entry['status']}: {cert} ({entry['days_remaining']} days, "
                f"not_after={entry['not_after']})"
            )
    return entries, errors


def print_report(entries: list[dict[str, Any]], threshold_days: int) -> None:
    print(f"cert-expiry: threshold={threshold_days}d certificates={len(entries)}")
    for entry in sorted(entries, key=lambda e: e["days_remaining"]):
        chain = ""
        if entry["chain_ok"] is not None:
            chain = f" chain={'ok' if entry['chain_ok'] else 'INVALID'}"
        print(
            f"  {entry['status']:<13} days={entry['days_remaining']:>8.1f} "
            f"{entry['file']}{chain}"
        )
        if entry["chain_error"]:
            print(f"      {entry['chain_error']}")


def write_json(path: str, entries: list[dict[str, Any]], threshold_days: int) -> None:
    payload = {
        "threshold_days": threshold_days,
        "checked_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "certificate_count": len(entries),
        "failures": [e for e in entries if e["status"] != "OK"],
        "certificates": entries,
    }
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def self_test() -> int:
    failures: list[str] = []

    def check(name: str, condition: bool, detail: str = "") -> None:
        if condition:
            print(f"self-test PASS: {name}")
        else:
            failures.append(name)
            print(f"self-test FAIL: {name} {detail}")

    def run(paths: list[str], threshold: int, *extra: str) -> tuple[int, str]:
        proc = pc._run(
            [
                sys.executable,
                str(Path(__file__).resolve()),
                "--paths",
                *paths,
                "--threshold-days",
                str(threshold),
                *extra,
            ],
            check=False,
        )
        return proc.returncode, proc.stdout + proc.stderr

    with tempfile.TemporaryDirectory(prefix="mf-expiry-") as tmp:
        root = Path(tmp)
        good = root / "good"
        good.mkdir()
        pc.make_pki(good, leaf_days=90)

        soon = root / "soon"
        soon.mkdir()
        pc.make_pki(soon, leaf_days=1)

        expired = root / "expired"
        expired.mkdir()
        pc.make_pki(expired, expired_leaf=True)

        rc, out = run([str(good)], 30)
        check("valid 90-day leaf passes a 30-day gate", rc == 0, out[-400:])

        rc, out = run([str(soon)], 30)
        check("1-day leaf fails a 30-day gate", rc == 1 and "soon" in out, out[-400:])

        rc, out = run([str(expired)], 30)
        check("expired leaf fails the gate", rc == 1 and "expired" in out, out[-400:])

        rc, out = run([str(good), str(soon), str(expired)], 30)
        check("mixed set fails and names the offenders", rc == 1 and "soon" in out and "expired" in out, out[-400:])

        broken = root / "broken.crt"
        broken.write_text("this is not a certificate\n")
        rc, out = run([str(broken)], 30)
        check("non-certificate file fails closed (exit 2)", rc == 2, out[-400:])

        # Wrong CA: leaf from one PKI verified against another CA must fail.
        other = root / "other"
        other.mkdir()
        pc.make_pki(other, leaf_days=90)
        mixed = root / "mixed"
        mixed.mkdir()
        (mixed / "leaf.crt").write_bytes((other / "leaf.crt").read_bytes())
        (mixed / "ca.crt").write_bytes((good / "ca.crt").read_bytes())
        rc, out = run([str(mixed)], 30)
        check("wrong-CA chain fails (exit 1)", rc == 1 and "CHAIN_INVALID" in out, out[-400:])

        # JSON summary is written and reflects the failure.
        json_path = root / "summary.json"
        rc, _ = run([str(soon)], 30, "--json", str(json_path))
        check("JSON summary written on failure", rc == 1 and json_path.is_file())
        if json_path.is_file():
            data = json.loads(json_path.read_text())
            check(
                "JSON summary flags the expiring certificate",
                any(c["status"] == "EXPIRING" for c in data["certificates"]),
            )

    if failures:
        print(f"\nself-test: {len(failures)} check(s) failed", file=sys.stderr)
        return 1
    print("self-test PASS: expiry gate detects expired/expiring/wrong-CA and fails closed")
    return 0


def main() -> int:
    args = parse_args()
    if args.self_test:
        try:
            return self_test()
        except pc.PkiError as exc:
            print(f"cert-expiry self-test error: {exc}", file=sys.stderr)
            return 2

    try:
        entries, errors = run_check(args.paths, args.threshold_days, args.ca)
    except pc.PkiError as exc:
        print(f"cert-expiry: ERROR: {exc}", file=sys.stderr)
        return 2
    except CheckError as exc:
        print(f"cert-expiry: ERROR: {exc}", file=sys.stderr)
        return 2

    print_report(entries, args.threshold_days)
    if args.json:
        write_json(args.json, entries, args.threshold_days)
    if errors:
        print(f"cert-expiry: FAIL ({len(errors)} problem(s))", file=sys.stderr)
        for error in errors:
            print(f"  {error}", file=sys.stderr)
        return 1
    print(f"cert-expiry: PASS ({len(entries)} certificate(s) beyond {args.threshold_days}d)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
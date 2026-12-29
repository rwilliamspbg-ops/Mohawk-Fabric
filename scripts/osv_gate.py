#!/usr/bin/env python3
"""Dependency vulnerability gate around osv-scanner, with SARIF output.

Consumes an osv-scanner JSON report (``--format json``) and applies a defined
threshold. Findings at or above the threshold fail the job; lower severities
and unknown severities are reported (SARIF + log) but do not block by default.

Severity source, in order:
  1. the advisory's ``database_specific.severity`` (e.g. GHSA "HIGH")
  2. a numeric CVSS score, if the scanner record provides one
  3. otherwise UNKNOWN -- reported, not blocked, because inventing severity
     would either block on noise or hide real issues.

Ignored IDs (exact advisory id, one per line, ``#`` comments allowed) are for
accepted, documented risk. An ignore entry that matches nothing is reported so
dead exceptions do not accumulate.

Exit codes
----------
0  no gating findings
1  at least one finding at/above the threshold (or a gating finding after
   ignores)
2  usage/tool error (missing/invalid report, scanner exit code other than 0/1,
   malformed input) -- fail closed
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

SEVERITY_RANK = {
    "CRITICAL": 4,
    "HIGH": 3,
    "MODERATE": 2,
    "MEDIUM": 2,
    "LOW": 1,
    "UNKNOWN": 0,
}
DEFAULT_FAIL_ON = "critical,high"


class GateError(RuntimeError):
    pass


def _parse_scanner_exit_code(value: str) -> int:
    """Accept a bare int or the workflow's 'osv_scanner_exit=N' form."""
    text = (value or "").strip()
    if "=" in text:
        text = text.rsplit("=", 1)[-1]
    try:
        return int(text, 10)
    except ValueError:
        raise argparse.ArgumentTypeError(f"invalid scanner exit code: {value!r}")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--report", help="osv-scanner JSON report")
    parser.add_argument("--sarif", help="write SARIF 2.1.0 to this path")
    parser.add_argument(
        "--fail-on",
        default=DEFAULT_FAIL_ON,
        help=f"comma-separated severities that block (default: {DEFAULT_FAIL_ON})",
    )
    parser.add_argument("--ignore", help="file of advisory IDs to accept (one per line)")
    parser.add_argument(
        "--scanner-exit-code",
        type=_parse_scanner_exit_code,
        default=0,
        help="osv-scanner's exit code (0=clean, 1=advisories, other=error); accepts "
        "'osv_scanner_exit=N' or a bare int",
    )
    parser.add_argument("--self-test", action="store_true", help="run gate logic tests, then exit")
    return parser.parse_args()


def normalize_severity(value: str) -> str:
    value = (value or "").strip().upper()
    if value in {"MODERATE", "MEDIUM"}:
        return "MODERATE"
    if value in {"CRITICAL", "HIGH", "LOW", "UNKNOWN"}:
        return value
    return "UNKNOWN"


def numeric_score(score: Any) -> float | None:
    if isinstance(score, (int, float)):
        return float(score)
    if isinstance(score, str):
        text = score.strip()
        if text.replace(".", "", 1).isdigit():
            return float(text)
    return None


def severity_of(vulnerability: dict[str, Any]) -> str:
    db_specific = vulnerability.get("database_specific") or {}
    declared = db_specific.get("severity")
    if isinstance(declared, str) and declared.strip():
        return normalize_severity(declared)

    for entry in vulnerability.get("severity") or []:
        if not isinstance(entry, dict):
            continue
        score = numeric_score(entry.get("score"))
        if score is not None:
            if score >= 9.0:
                return "CRITICAL"
            if score >= 7.0:
                return "HIGH"
            if score >= 4.0:
                return "MODERATE"
            if score > 0:
                return "LOW"
    return "UNKNOWN"


def load_ignore(path: str | None) -> set[str]:
    if not path:
        return set()
    file = Path(path)
    if not file.is_file():
        raise GateError(f"ignore file not found: {file}")
    ids: set[str] = set()
    for line in file.read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            ids.add(line)
    return ids


def collect_findings(report: dict[str, Any]) -> list[dict[str, Any]]:
    findings: list[dict[str, Any]] = []
    for result in report.get("results") or []:
        source = result.get("source") or {}
        lockfile = str(source.get("path") or "")
        if os.path.isabs(lockfile):
            # Keep SARIF/artifact paths repo-relative regardless of how the
            # scanner was invoked.
            lockfile = os.path.relpath(lockfile)
        for package in result.get("packages") or []:
            pkg = package.get("package") or {}
            name = pkg.get("name") or "unknown"
            version = pkg.get("version") or "unknown"
            ecosystem = pkg.get("ecosystem") or "unknown"
            for vulnerability in package.get("vulnerabilities") or []:
                vuln_id = str(vulnerability.get("id") or "unknown")
                findings.append(
                    {
                        "id": vuln_id,
                        "package": name,
                        "version": version,
                        "ecosystem": ecosystem,
                        "lockfile": lockfile,
                        "severity": severity_of(vulnerability),
                        "summary": str(vulnerability.get("summary") or "")[:300],
                        "aliases": [str(a) for a in (vulnerability.get("aliases") or [])],
                    }
                )
    return findings


def evaluate(
    findings: list[dict[str, Any]],
    fail_on: set[str],
    ignored: set[str],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str]]:
    gating: list[dict[str, Any]] = []
    reported: list[dict[str, Any]] = []
    all_ids: set[str] = set()
    for finding in findings:
        all_ids.add(finding["id"])
        all_ids.update(finding["aliases"])

    for finding in findings:
        ids = {finding["id"], *finding["aliases"]}
        if ids & ignored:
            continue
        item = dict(finding)
        item["blocking"] = finding["severity"] in fail_on
        (gating if item["blocking"] else reported).append(item)

    # Ignore entries that match no advisory are dead exceptions.
    dead = sorted(ignored - all_ids)
    return gating, reported, dead


def build_sarif(
    gating: list[dict[str, Any]], reported: list[dict[str, Any]]
) -> dict[str, Any]:
    results: list[dict[str, Any]] = []
    rules: dict[str, dict[str, Any]] = {}

    for item in gating + reported:
        severity = item["severity"]
        rule_id = item["id"]
        rules.setdefault(
            rule_id,
            {
                "id": rule_id,
                "name": rule_id,
                "shortDescription": {
                    "text": f"{item['package']}@{item['version']} ({item['ecosystem']}): {item['summary']}"
                    [:400]
                },
                "helpUri": None,
            },
        )
        level = "error" if item["blocking"] else "warning"
        fingerprint = hashlib.sha256(
            f"{item['id']}|{item['package']}|{item['version']}|{item['lockfile']}".encode()
        ).hexdigest()[:32]
        results.append(
            {
                "ruleId": rule_id,
                "level": level,
                "message": {
                    "text": (
                        f"{severity} dependency vulnerability {item['id']} in "
                        f"{item['package']}@{item['version']} ({item['ecosystem']}) "
                        f"via {item['lockfile']}"
                    )
                },
                "locations": [
                    {
                        "physicalLocation": {
                            "artifactLocation": {"uri": item["lockfile"] or "unknown"},
                            "region": {"startLine": 1},
                        }
                    }
                ],
                "partialFingerprints": {"osvGate": fingerprint},
            }
        )

    return {
        "$schema": "https://json.schemastore.org/sarif-2.1.0.json",
        "version": "2.1.0",
        "runs": [
            {
                "$tool": {
                    "driver": {
                        "name": "osv-scanner",
                        "informationUri": "https://github.com/google/osv-scanner",
                    }
                },
                "rules": list(rules.values()),
                "results": results,
            }
        ],
    }


def self_test() -> int:
    failures: list[str] = []

    def check(name: str, condition: bool, detail: str = "") -> None:
        if condition:
            print(f"self-test PASS: {name}")
        else:
            failures.append(name)
            print(f"self-test FAIL: {name} {detail}")

    def report_with(*vulns: dict[str, Any]) -> dict[str, Any]:
        packages = []
        for index, (severity, vid) in enumerate(vulns):
            vulnerability: dict[str, Any] = {"id": vid, "summary": f"test {vid}"}
            if severity is not None:
                vulnerability["database_specific"] = {"severity": severity}
            packages.append(
                {
                    "package": {
                        "name": f"pkg{index}",
                        "version": "1.0.0",
                        "ecosystem": "crates.io",
                    },
                    "vulnerabilities": [vulnerability],
                }
            )
        return {"results": [{"source": {"path": f"Cargo.lock"}, "packages": packages}]}

    def run(report: dict[str, Any], *extra: str) -> tuple[int, str, dict | None]:
        with tempfile.TemporaryDirectory(prefix="mf-osv-") as tmp:
            report_path = Path(tmp) / "osv.json"
            report_path.write_text(json.dumps(report), encoding="utf-8")
            sarif_path = Path(tmp) / "osv.sarif"
            proc = subprocess.run(
                [
                    sys.executable,
                    str(Path(__file__).resolve()),
                    "--report",
                    str(report_path),
                    "--sarif",
                    str(sarif_path),
                    *extra,
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            sarif = json.loads(sarif_path.read_text()) if sarif_path.is_file() else None
            return proc.returncode, proc.stdout + proc.stderr, sarif

    high = report_with(("HIGH", "GHSA-high"), (None, "RUSTSEC-unmaintained"), ("LOW", "RUSTSEC-low"))
    rc, out, sarif = run(high, "--fail-on", "critical,high")
    check("HIGH blocks, LOW/UNKNOWN do not", rc == 1, out[-400:])
    if sarif:
        levels = {r["level"] for r in sarif["runs"][0]["results"]}
        check("SARIF marks the gating finding as error", "error" in levels, str(levels))
        check("SARIF includes non-gating findings as warnings", "warning" in levels, str(levels))

    rc, _, _ = run(high, "--fail-on", "critical,high,unknown,moderate,low")
    check("widening the threshold blocks UNKNOWN too", rc == 1)

    rc, _, _ = run(high, "--fail-on", "critical")
    check("only CRITICAL blocks under that threshold", rc == 0)

    rc, _, _ = run(report_with((None, "RUSTSEC-unmaintained")), "--fail-on", "critical,high")
    check("UNKNOWN severity alone does not block by default", rc == 0, rc)

    with tempfile.TemporaryDirectory(prefix="mf-osv-ignore-") as tmp:
        ignore = Path(tmp) / "ignore.txt"
        ignore.write_text("# accepted risk\nGHSA-high\n", encoding="utf-8")
        rc, _, _ = run(high, "--fail-on", "critical,high", "--ignore", str(ignore))
        check("ignored advisory no longer blocks", rc == 0, rc)

    rc, _, _ = run(high, "--fail-on", "critical,high", "--ignore", "/does/not/exist.txt")
    check("missing ignore file fails closed (exit 2)", rc == 2, rc)

    rc, _, _ = run({"not": "a report"}, "--fail-on", "critical,high")
    check("malformed report fails closed (exit 2)", rc == 2, rc)

    rc, _, _ = run(high, "--fail-on", "critical,high", "--scanner-exit-code", "3")
    check("scanner error exit code fails closed (exit 2)", rc == 2, rc)

    rc, _, _ = run(high, "--fail-on", "critical,high", "--scanner-exit-code", "1")
    check("scanner exit 1 with a valid report is evaluated", rc == 1, rc)

    rc, _, _ = run(high, "--fail-on", "critical,high", "--scanner-exit-code", "osv_scanner_exit=3")
    check("scanner exit code accepts the workflow key=value form", rc == 2, rc)

    if failures:
        print(f"\nself-test: {len(failures)} check(s) failed", file=sys.stderr)
        return 1
    print("self-test PASS: OSV gate applies the threshold, emits SARIF, and fails closed")
    return 0


def main() -> int:
    args = parse_args()
    if args.self_test:
        try:
            return self_test()
        except GateError as exc:
            print(f"osv-gate self-test error: {exc}", file=sys.stderr)
            return 2

    if not args.report:
        print("osv-gate: ERROR: --report is required", file=sys.stderr)
        return 2

    try:
        fail_on = {part.strip().upper() for part in args.fail_on.split(",") if part.strip()}
        unknown_severities = fail_on - set(SEVERITY_RANK)
        if unknown_severities:
            raise GateError(f"unknown severity in --fail-on: {sorted(unknown_severities)}")
        ignored = load_ignore(args.ignore)
    except GateError as exc:
        print(f"osv-gate: ERROR: {exc}", file=sys.stderr)
        return 2

    if args.scanner_exit_code not in (0, 1):
        print(
            f"osv-gate: ERROR: osv-scanner exit code {args.scanner_exit_code} is not 0/1 "
            "(scanner failure, not a clean scan)",
            file=sys.stderr,
        )
        return 2

    report_path = Path(args.report)
    if not report_path.is_file():
        print(f"osv-gate: ERROR: report not found: {report_path}", file=sys.stderr)
        return 2
    try:
        report = json.loads(report_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        print(f"osv-gate: ERROR: report is not valid JSON: {exc}", file=sys.stderr)
        return 2
    if not isinstance(report, dict) or "results" not in report:
        print("osv-gate: ERROR: report has no 'results' array", file=sys.stderr)
        return 2

    findings = collect_findings(report)
    gating, reported, dead_ignores = evaluate(findings, fail_on, ignored)

    print(f"osv-gate: findings={len(findings)} gating={len(gating)} reported={len(reported)}")
    for item in gating + reported:
        print(
            f"  {'BLOCK' if item['blocking'] else 'WARN '} {item['severity']:<8} "
            f"{item['id']} {item['package']}@{item['version']} ({item['ecosystem']}) "
            f"via {item['lockfile']}"
        )
    for vuln_id in dead_ignores:
        print(f"osv-gate: WARN ignore entry matches nothing: {vuln_id}", file=sys.stderr)

    if args.sarif:
        sarif_path = Path(args.sarif)
        sarif_path.parent.mkdir(parents=True, exist_ok=True)
        sarif_path.write_text(
            json.dumps(build_sarif(gating, reported), indent=2) + "\n", encoding="utf-8"
        )
        print(f"osv-gate: SARIF written to {sarif_path}")

    if gating:
        print(f"osv-gate: FAIL ({len(gating)} gating finding(s))", file=sys.stderr)
        return 1
    print("osv-gate: PASS (no findings at or above the threshold)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
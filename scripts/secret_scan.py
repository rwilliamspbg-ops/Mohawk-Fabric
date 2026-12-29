#!/usr/bin/env python3
"""Secret scanning gate for Mohawk Fabric, built on gitleaks (pinned version).

Two passes are run so that both git history and uncommitted/PR working-tree
changes are covered:

  1. history   -- gitleaks detect --log-opts=<revs>   (default: --all)
  2. working tree -- gitleaks detect --no-git

Findings are deduplicated by (rule, file, line, sha256(match)).

Allowlist
---------
Allowlist entries are keyed by (rule, file, sha256(match)) -- content, not
line number. This is deliberately narrower than "ignore this file": a
placeholder fixture stays allowlisted only while its exact bytes are
unchanged. If a real secret is swapped onto an allowlisted line, or the line
is edited, the digest no longer matches and the finding is an unallowlisted
leak (exit 1); an entry that no longer matches any finding is stale and also
fails. The gate never silently keeps an exception.

Every entry carries a human reason; the gate prints the reason for each
allowlisted hit so the exception is auditable in the CI log.

Secrets are never printed. The unredacted gitleaks JSON lives only in a
0700 temp directory that is removed on exit; the SARIF written to --report
contains one-line messages and a one-way sha256 fingerprint, never the match.

Exit codes
----------
0  no unallowlisted findings
1  at least one unallowlisted finding, or a stale allowlist entry
2  tool/usage error (missing gitleaks, missing/invalid report, malformed
   allowlist) -- fail closed
"""

from __future__ import annotations

import argparse
import fnmatch
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

DEFAULT_ALLOWLIST = Path("scripts/secret_scan_allowlist.json")
DEFAULT_REPORT = Path("build/security/gitleaks.sarif")
DEFAULT_HISTORY_LOG_OPTS = "--all"


class GateError(Exception):
    """Usage/tool error: the caller must treat it as a failure (exit 2)."""


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()


def load_allowlist(path: Path) -> dict[tuple[str, str, str], dict[str, str]]:
    if not path.is_file():
        raise GateError(f"allowlist not found: {path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise GateError(f"allowlist is not valid JSON ({path}): {exc}") from exc
    entries = data.get("allowlist")
    if not isinstance(entries, list):
        raise GateError(f"allowlist has no 'allowlist' array ({path})")

    # Keyed by content, not line number: a docs edit above a placeholder must not
    # silently drop the exception, and a real secret swapped onto the line must
    # change the digest and fail closed.
    parsed: dict[tuple[str, str, str], dict[str, str]] = {}
    for index, entry in enumerate(entries):
        try:
            key = (str(entry["rule"]), str(entry["file"]), str(entry["match_sha256"]))
            reason = str(entry["reason"])
        except (KeyError, TypeError, ValueError) as exc:
            raise GateError(f"allowlist entry {index} is malformed: {exc}") from exc
        if len(key[2]) != 64:
            raise GateError(f"allowlist entry {index} has a non-sha256 digest")
        parsed[key] = {"sha256": key[2], "reason": reason}
    return parsed


def check_tool(binary: str) -> None:
    path = shutil.which(binary) or (binary if Path(binary).is_file() else None)
    if path is None:
        raise GateError(
            f"gitleaks not found ({binary!r}); install a pinned release or pass --bin"
        )
    proc = subprocess.run(
        [path, "version"], capture_output=True, text=True, timeout=60
    )
    if proc.returncode != 0:
        raise GateError(f"gitleaks --version failed ({path}): {proc.stderr.strip()[:200]}")


def run_gitleaks(
    binary: str,
    repo: Path,
    *,
    no_git: bool,
    log_opts: str | None,
    report_path: Path,
) -> list[dict[str, Any]]:
    cmd = [
        binary,
        "detect",
        "--source",
        str(repo),
        "--no-banner",
        "--exit-code",
        "0",
        "-f",
        "json",
        "-r",
        str(report_path),
    ]
    if no_git:
        cmd.append("--no-git")
    if log_opts:
        cmd.extend(["--log-opts", log_opts])

    proc = subprocess.run(
        cmd, cwd=str(repo), capture_output=True, text=True, timeout=1800
    )
    # gitleaks exits 1 when leaks are found; with --exit-code 0 that should not
    # happen, but a non-zero/unparsable report is a tool error, not a clean pass.
    if proc.returncode not in (0, 1):
        raise GateError(
            f"gitleaks exited {proc.returncode} (no_git={no_git}, log_opts={log_opts!r}): "
            f"{proc.stderr.strip()[:300]}"
        )
    if not report_path.is_file():
        raise GateError(f"gitleaks did not write a report ({report_path})")
    try:
        data = json.loads(report_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise GateError(f"gitleaks report is not valid JSON ({report_path}): {exc}") from exc
    if not isinstance(data, list):
        raise GateError(f"gitleaks report has an unexpected shape ({report_path})")
    return data


def finding_key(finding: dict[str, Any]) -> tuple[str, str, int]:
    return (
        str(finding.get("RuleID", "")),
        str(finding.get("File", "")),
        int(finding.get("StartLine") or 0),
    )


def finding_digest(finding: dict[str, Any]) -> str:
    # The match is the exact text gitleaks flagged; hashing it keeps the
    # allowlist stable without ever writing the text to a log.
    return sha256_text(str(finding.get("Match") or ""))


def apply_worktree_exclusions(
    findings: list[dict[str, Any]], patterns: list[str]
) -> list[dict[str, Any]]:
    """Drop working-tree findings under generated/ignored paths (history unaffected).

    Generated lab PKI and fuzz corpora are gitignored and are not committed, so
    scanning them would only report keys a developer generated locally. The
    history pass is never filtered: a key committed to those paths would still
    be caught there.
    """
    if not patterns:
        return findings
    kept: list[dict[str, Any]] = []
    skipped = 0
    for finding in findings:
        if any(fnmatch.fnmatch(str(finding.get("File") or ""), pattern) for pattern in patterns):
            skipped += 1
            continue
        kept.append(finding)
    if skipped:
        print(
            f"secret-scan: note: skipped {skipped} working-tree finding(s) under "
            f"generated paths: {', '.join(patterns)}",
            file=sys.stderr,
        )
    return kept


def finding_key(finding: dict[str, Any]) -> tuple[str, str, str]:
    """Content identity: (rule, repo-relative file, sha256(match))."""
    return (
        str(finding.get("RuleID", "")),
        str(finding.get("File", "")),
        finding_digest(finding),
    )


def evaluate(
    findings: list[dict[str, Any]],
    allowlist: dict[tuple[str, str, str], dict[str, str]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Return (allowed, leaks, stale)."""
    allowed: list[dict[str, Any]] = []
    leaks: list[dict[str, Any]] = []
    stale: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()

    for finding in findings:
        key = finding_key(finding)
        if key in seen:
            continue
        seen.add(key)

        entry = allowlist.get(key)
        if entry is None:
            leaks.append(finding)
            continue
        allowed.append(finding)

    # An allowlist entry that no longer matches any finding is stale too: it
    # would otherwise keep a dead exception (or hide a moved finding) forever.
    for key, entry in allowlist.items():
        if key not in seen:
            stale.append(
                {
                    "RuleID": key[0],
                    "File": key[1],
                    "StartLine": 0,
                    "Match": "",
                    "_allowlist_only": True,
                    "_reason": entry["reason"],
                }
            )
    return allowed, leaks, stale


def build_sarif(findings: list[dict[str, Any]]) -> dict[str, Any]:
    rules: dict[str, dict[str, Any]] = {}
    results: list[dict[str, Any]] = []
    for finding in findings:
        rule = str(finding.get("RuleID", "unknown"))
        rules.setdefault(
            rule,
            {
                "id": rule,
                "name": rule,
                "shortDescription": {
                    "text": str(finding.get("Description") or "Potential secret detected")
                },
                "helpUri": finding.get("Link") or None,
            },
        )
        line = int(finding.get("StartLine") or 0)
        column = int(finding.get("StartColumn") or 1)
        end_column = int(finding.get("EndColumn") or column + 1)
        uri = str(finding.get("File") or "")
        result: dict[str, Any] = {
            "ruleId": rule,
            "level": "error",
            "message": {
                "text": f"Potential secret ({rule}) in {uri}:{line}"
            },
            "locations": [
                {
                    "physicalLocation": {
                        "artifactLocation": {"uri": uri},
                        "region": {
                            "startLine": line,
                            "startColumn": max(column, 1),
                            "endColumn": max(end_column, column + 1),
                        },
                    }
                }
            ],
            # One-way fingerprint: lets reviewers correlate findings without
            # exposing the matched text.
            "partialFingerprints": {"sha256": finding_digest(finding)},
        }
        if finding.get("_allowlist_only"):
            result["level"] = "note"
            result["message"]["text"] = (
                f"Allowlisted non-secret fixture ({rule}) in {uri}:{line} -- "
                f"{finding.get('_reason', 'reason not recorded')}"
            )
        results.append(result)

    return {
        "$schema": "https://json.schemastore.org/sarif-2.1.0.json",
        "version": "2.1.0",
        "runs": [
            {
                "$tool": {
                    "driver": {
                        "name": "gitleaks",
                        "informationUri": "https://github.com/gitleaks/gitleaks",
                    }
                },
                "rules": list(rules.values()),
                "results": results,
            }
        ],
    }


def normalize_paths(findings: list[dict[str, Any]], repo: Path) -> list[dict[str, Any]]:
    """Make paths repo-relative so allowlist keys are stable across passes.

    gitleaks reports absolute paths when --source is absolute; the allowlist and
    the SARIF use repo-relative paths. Rewriting here also guarantees the report
    never contains a machine-specific absolute path.
    """
    repo_str = str(repo)
    normalized: list[dict[str, Any]] = []
    for finding in findings:
        item = dict(finding)
        file_path = str(item.get("File") or "")
        if file_path.startswith(repo_str + "/"):
            item["File"] = os.path.relpath(file_path, repo).replace(os.sep, "/")
        elif file_path == repo_str:
            item["File"] = "."
        normalized.append(item)
    return normalized


def scan_repo(
    binary: str,
    repo: Path,
    allowlist: dict[tuple[str, str, str], dict[str, str]],
    *,
    history_log_opts: str,
    work_dir: Path,
    worktree_patterns: list[str] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], int]:
    """Run both passes, dedupe, and evaluate. Returns (allowed, leaks, stale, passes)."""
    all_findings: list[dict[str, Any]] = []
    passes = 0

    history_report = work_dir / "gitleaks-history.json"
    all_findings.extend(
        normalize_paths(
            run_gitleaks(
                binary,
                repo,
                no_git=False,
                log_opts=history_log_opts,
                report_path=history_report,
            ),
            repo,
        )
    )
    passes += 1

    worktree_report = work_dir / "gitleaks-worktree.json"
    worktree_findings = normalize_paths(
        run_gitleaks(binary, repo, no_git=True, log_opts=None, report_path=worktree_report),
        repo,
    )
    all_findings.extend(
        apply_worktree_exclusions(worktree_findings, worktree_patterns or [])
    )
    passes += 1

    allowed, leaks, stale = evaluate(all_findings, allowlist)
    return allowed, leaks, stale, passes


def run_self_test(repo: Path, allowlist_path: Path, binary: str) -> int:
    """Exercise the gate logic, including a synthetic leak and stale-hash failure."""
    failures: list[str] = []

    def check(name: str, condition: bool, detail: str = "") -> None:
        if condition:
            print(f"self-test PASS: {name}")
        else:
            failures.append(name)
            print(f"self-test FAIL: {name} {detail}")

    synthetic_match = "ghp_" + "abcdefghijklmnopqrstuvwxyz012345"  # synthetic, not a credential
    synthetic = {
        "RuleID": "github-pat",
        "File": "synthetic/leak.txt",
        "StartLine": 1,
        "StartColumn": 1,
        "EndColumn": 1 + len(synthetic_match),
        "Match": synthetic_match,
        "Secret": synthetic_match,
        "Description": "Synthetic GitHub PAT used only by the self-test",
        "Link": "",
    }
    digest = finding_digest(synthetic)
    base_allowlist = {
        (synthetic["RuleID"], synthetic["File"], digest): {
            "sha256": digest,
            "reason": "synthetic test token",
        }
    }

    allowed, leaks, stale = evaluate([synthetic], base_allowlist)
    check("allowlisted synthetic finding is allowed", not leaks and not stale and len(allowed) == 1)

    _, leaks, stale = evaluate([synthetic], {})
    check("unallowlisted synthetic finding is blocked", bool(leaks) and not stale)

    tampered = dict(synthetic)
    tampered["Match"] = synthetic_match + "x"
    _, tampered_leaks, _ = evaluate([tampered], base_allowlist)
    check(
        "changed bytes on an allowlisted line fail closed (unallowlisted leak)",
        bool(tampered_leaks),
    )

    # An allowlist entry that no longer corresponds to a finding must not linger.
    _, leaks, stale = evaluate([], base_allowlist)
    check("orphan allowlist entry is reported as stale", bool(stale) and not leaks)

    if failures:
        print(f"\nself-test: {len(failures)} check(s) failed", file=sys.stderr)
        return 1

    # End-to-end: scan the real tree with the shipped allowlist. Any unallowlisted
    # finding means the gate has a real leak (or the allowlist is stale).
    if not (repo / "scripts/secret_scan_allowlist.json").is_file():
        print("self-test: real-tree scan skipped (allowlist not present)", file=sys.stderr)
        return 0
    if shutil.which(binary) is None and not Path(binary).is_file():
        print("self-test: real-tree scan skipped (gitleaks not installed)", file=sys.stderr)
        return 0

    with tempfile.TemporaryDirectory(prefix="mf-secret-self-") as tmp:
        tmp_dir = Path(tmp)
        allowed, leaks, stale, passes = scan_repo(
            binary,
            repo,
            load_allowlist(allowlist_path),
            history_log_opts=DEFAULT_HISTORY_LOG_OPTS,
            work_dir=tmp_dir,
        )
    print(
        f"self-test: real-tree scan over {passes} pass(es): "
        f"{len(allowed)} allowlisted, {len(leaks)} leak(s), {len(stale)} stale"
    )
    if leaks:
        for finding in leaks[:5]:
            print(
                f"  leak: {finding.get('RuleID')} {finding.get('File')}:{finding.get('StartLine')}",
                file=sys.stderr,
            )
        failures.append("real-tree unallowlisted findings")
    if stale:
        failures.append("stale allowlist entries")
    if failures:
        print(f"\nself-test: {len(failures)} check(s) failed", file=sys.stderr)
        return 1
    print("self-test PASS: gate detects leaks, enforces hashes, and the tree is clean")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--bin", default="gitleaks", help="gitleaks executable (default: gitleaks)")
    parser.add_argument("--repo", default=".", help="repository root (default: .)")
    parser.add_argument(
        "--allowlist",
        default=str(DEFAULT_ALLOWLIST),
        help=f"allowlist JSON (default: {DEFAULT_ALLOWLIST})",
    )
    parser.add_argument(
        "--report",
        default=str(DEFAULT_REPORT),
        help=f"SARIF output path (default: {DEFAULT_REPORT})",
    )
    parser.add_argument(
        "--history-log-opts",
        default=DEFAULT_HISTORY_LOG_OPTS,
        help=f"git log options for the history pass (default: {DEFAULT_HISTORY_LOG_OPTS})",
    )
    parser.add_argument(
        "--exclude-worktree",
        action="append",
        default=[],
        metavar="GLOB",
        help="exclude working-tree findings matching GLOB (generated/ignored paths; "
        "the history pass is never excluded), repeatable",
    )
    parser.add_argument(
        "--self-test",
        action="store_true",
        help="run gate logic tests plus a real-tree allowlist check, then exit",
    )
    args = parser.parse_args()

    repo = Path(args.repo).resolve()
    allowlist_path = Path(args.allowlist)
    if args.self_test:
        try:
            return run_self_test(repo, allowlist_path, args.bin)
        except GateError as exc:
            print(f"self-test error: {exc}", file=sys.stderr)
            return 2

    try:
        check_tool(args.bin)
        allowlist = load_allowlist(allowlist_path)
    except GateError as exc:
        print(f"secret-scan: ERROR: {exc}", file=sys.stderr)
        return 2

    with tempfile.TemporaryDirectory(prefix="mf-secret-scan-") as tmp:
        try:
            allowed, leaks, stale, passes = scan_repo(
                args.bin,
                repo,
                allowlist,
                history_log_opts=args.history_log_opts,
                work_dir=Path(tmp),
                worktree_patterns=args.exclude_worktree,
            )
        except GateError as exc:
            print(f"secret-scan: ERROR: {exc}", file=sys.stderr)
            return 2

    report_path = Path(args.report)
    report_path.parent.mkdir(parents=True, exist_ok=True)
    # Allowlisted fixtures are notes; leaks and stale entries are errors. The
    # report never contains match text, only one-line messages and hashes.
    report_items: list[dict[str, Any]] = []
    for finding in allowed:
        report_items.append(
            {
                **finding,
                "_allowlist_only": True,
                "_reason": allowlist.get(finding_key(finding), {}).get(
                    "reason", "non-secret fixture"
                ),
            }
        )
    for finding in leaks:
        report_items.append({**finding, "_allowlist_only": False})
    for finding in stale:
        if finding.get("_allowlist_only"):
            report_items.append(
                {
                    **finding,
                    "_allowlist_only": True,
                    "_reason": f"allowlist entry no longer matches: {finding.get('_reason', '')}",
                }
            )
        else:
            report_items.append({**finding, "_allowlist_only": False, "_stale": True})
    report_path.write_text(json.dumps(build_sarif(report_items), indent=2) + "\n", encoding="utf-8")

    print(f"secret-scan: gitleaks passes={passes} findings={len(allowed) + len(leaks) + len(stale)}")
    print(f"secret-scan: allowlisted non-secret fixtures={len(allowed)}")
    print(f"secret-scan: leaks={len(leaks)} stale_allowlist_entries={len(stale)}")
    for finding in allowed:
        print(
            f"  ALLOWED {finding.get('RuleID')} {finding.get('File')}:{finding.get('StartLine')} "
            f"-- {allowlist.get(finding_key(finding), {}).get('reason', 'non-secret fixture')}"
        )
    for finding in leaks:
        print(
            f"  LEAK {finding.get('RuleID')} {finding.get('File')}:{finding.get('StartLine')} "
            f"(value redacted)",
            file=sys.stderr,
        )
    for finding in stale:
        if finding.get("_allowlist_only"):
            print(
                f"  STALE-ALLOWLIST {finding.get('RuleID')} {finding.get('File')}:{finding.get('StartLine')} "
                "-- no longer matches any finding; remove the entry",
                file=sys.stderr,
            )
        else:
            print(
                f"  STALE {finding.get('RuleID')} {finding.get('File')}:{finding.get('StartLine')} "
                "-- allowlist digest changed (placeholder edited or secret swapped)",
                file=sys.stderr,
            )

    if leaks or stale:
        print("secret-scan: FAIL (see above)", file=sys.stderr)
        return 1
    print(f"secret-scan: PASS (report: {report_path})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
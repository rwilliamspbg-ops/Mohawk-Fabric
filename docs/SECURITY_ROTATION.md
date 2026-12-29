# Security rotation — 2026-12-29

Status: active. Owner: release/security lead (Parent-office). Last updated:
2026-12-29 (PST).

## 1. Incident record and current state

A superseded Phase 1 import commit briefly included Ghostlink runtime key files.
That commit was removed from the current branch and tags, the exposed key was
replaced, and the repository was recreated so the old commit is no longer
reachable. The current branch contains no runtime key material; local key files
are untracked and mode `0600`.

The active root Ghostlink key was not the exposed value and was not changed.

Current security state:

- No private release, TLS CA, or TLS signing key is committed to this repository.
- TLS lab/ops certificates are generated on demand by `scripts/gen_certs.sh`
  into `security/certs/` (gitignored, keys mode `0600`). That directory is a
  lab/ops PKI, not a production CA.
- Release signing defaults to a dry run with an ephemeral key
  (`scripts/sign_release.sh`). Persistent release keys, when used, live in a
  secret store/HSM and are never committed; v1.0.0–v1.0.3 were signed with a
  persistent pinned EC P-256 key on the operator host (local, not KMS/HSM/OIDC),
  and no key is committed. The post-v1.0.2 Helm fixes `d38e21d` and
  `7051614` are in v1.0.3, signed/published from `6f42241` (`dirty_tree: false`).
- The optional remote plugin remains post-v1.0 and mTLS-only. There are no
  production WAN, full-model FL, or remote-plugin claims in this document or in
  the core release path.

## 2. Assets, owners, and default schedules

| Asset | Where it lives | Default rotation | Emergency trigger | Owner |
| --- | --- | --- | --- | --- |
| TLS root/offline CA key | Offline/HSM in production; lab `security/certs/ca.key` (gitignored) | 12–24 months, or on suspicion | Compromise, algorithm/scope change | Security lead |
| TLS intermediate (if used) | Internal CA/issuing system | 12 months or per renewal | Compromise, scope change | Security lead |
| TLS leaf certificates (Gateway, control plane, workers) | Node secret stores / lab `security/certs` | 90 days, automated with overlap | Near expiry, compromise, SAN drift | Platform/Node owner |
| Persistent release signing key | Release secret store/HSM or operator-host key file, never repo | 12 months or per release | Compromise, personnel change | Release manager |
| Cosign/keyless signing | OIDC short-lived certificate + transparency log | Per signature (short-lived) | OIDC/IDP compromise, log anomaly | Release manager/CI owner |
| GitHub secrets, PATs, SSH keys, registry credentials | GitHub/secret manager | 90 days or role change | Exposure, exit, audit finding | CI/release owner |
| SBOM + signatures | Release artifacts / `build/security` | Per release | Rebuild, dependency change, signature verification failure | Release manager |

Schedules are defaults, not legal advice. A shorter interval is required when a
key is used more broadly or stored more weakly. Record the actual interval and
evidence in the release/security log.

## 3. TLS certificate rotation (leaf)

Goal: replace a leaf without downtime and without changing the trust anchor
during a normal rotation.

1. Generate new leaves from the **existing** CA into a separate directory:

   ```bash
   ./scripts/gen_certs.sh \
     --out /tmp/mtls-new \
     --ca-dir security/certs \
     --days 90 \
     --renew
   ```

   `--renew` reuses `ca.crt`/`ca.key` and issues new gateway, worker, and client
   leaves. When `--out` differs from `--ca-dir`, the old leaves remain in place
   for the overlap window. When it is the same directory, the script moves old
   leaves to `*.crt.old`/`*.key.old`; treat those as overlap material and remove
   them only after step 6.

2. Verify chains and confirm the CA is unchanged:

   ```bash
   openssl verify -CAfile security/certs/ca.crt \
     /tmp/mtls-new/gateway.crt /tmp/mtls-new/worker.crt /tmp/mtls-new/client.crt
   openssl x509 -in security/certs/ca.crt -noout -fingerprint -sha256
   openssl x509 -in /tmp/mtls-new/gateway.crt -noout -dates -subject -ext subjectAltName
   ```

3. Check overlap and identity drift with the mTLS policy helper (same code path
   as the Go package):
   - new `NotBefore` is before old `NotAfter` (overlap exists),
   - new `NotAfter` exceeds old `NotAfter` by the required grace/rollback window,
   - DNS/IP/URI SAN sets are identical,
   - both certificates are valid at the deployment time.

   `security/mtls.ValidateRotation` implements these rules; keep the grace window
   at least as long as the slowest client reconnect/retry plus a margin.

4. Deploy new leaf/key pairs to Gateway, control plane, and workers. Keep old
   key material available for rollback. Clients trust the same CA (or both CAs
   during a CA rotation). Servers should present the new certificate as soon as
   it is valid; clients do not need to change if the CA is unchanged.

5. Monitor:
   - handshake failures and client-cert rejection rates,
   - expiry dates (`openssl x509 -enddate -noout -in …`),
   - audit records showing the new peer fingerprints,
   - any worker that fails to pick up the new certificate.

6. After the grace window (and after all clients/workers have been observed on
   the new certificate), remove old certificates/keys, update inventories and
   runbooks, and record old/new fingerprints, approver, timestamp, and evidence
   path. Remove `*.old` material securely.

Rollback (leaf, same CA): redeploy the `*.crt.old`/`*.key.old` pair, verify, and
keep the new pair available. If the CA itself changed, see section 4.

## 4. CA rotation

CA rotation is a trust-anchor change and affects every client and server.

1. Keep the root key offline/HSM-backed. Use an intermediate for day-to-day
   issuance if the deployment supports it. Generate the new CA/intermediate with
   a distinct name and scope, and record fingerprints.
2. Publish both old and new roots to every trust store (a CA bundle containing
   both), or cross-sign during the transition if your PKI supports it.
3. Reissue leaves from the new intermediate/CA, using the same SAN/EKU rules.
4. Deploy servers with new leaves while clients trust both roots. Verify
   handshakes with both old and new client certificates where applicable.
5. After all clients and servers are on the new trust anchor, remove the old
   root/intermediate from trust stores, revoke it if your PKI supports
   revocation, and record completion.
6. For the lab, `scripts/gen_certs.sh` creates a new CA when run without
   `--renew`. Lab CA rotation therefore means generating a new PKI and
   reissuing every leaf, then updating every local trust store; there is no
   automatic multi-root bundle in the lab script. Production must use an
   internal CA/HSM with a controlled cross-certificate or bundle rollout.

The lab PKI has no CRL/OCSP/revocation-list service. If a lab CA/leaf is
compromised, remove trust and reissue; production must use an internal CA/HSM
with revocation and expiry monitoring.

## 5. Release signing key rotation

Default path: `make sign-release` / `scripts/sign_release.sh` is a dry run with
a fresh ephemeral key. It signs and verifies a smoke or artifact bundle, writes
only public certificate/signature files, and deletes the private key. This is
the reproducible path used in CI and for rehearsals.

Persistent release signing:

1. Store the private key in a secret manager/HSM accessible only to the release
   identity. Record its fingerprint and the certificate/subj in the release
   notes or a signing registry. For the releases on record (v1.0.0–v1.0.3), the
   key was a persistent pinned local EC P-256 key on the operator host, not
   KMS/HSM/OIDC; production should move to a secret manager/HSM.
2. To sign a release: `scripts/sign_release.sh --publish --artifacts dist
   --key /path/to/release.key --out build/security/release`. The script hashes
   every artifact, signs `SHA256SUMS` and `manifest.json`, verifies both,
   writes public files only, and refuses publication without `--key`.
3. Rotation: generate a new key/certificate, sign a new manifest/bundle with
   the new key, publish the new certificate/fingerprint, and keep the old
   certificate available until consumers no longer rely on it. Old artifacts
   keep their old signatures; do not retroactively relabel them as signed by
   the new key. If the old key is compromised, treat section 7 as urgent and
   re-sign/re-release affected artifacts.
4. Cosign/keyless signing uses an OIDC short-lived certificate and a transparency
   log; rotation is per signature and is monitored through the log/IDP. The
   bundled script does not implement cosign because the cosign builds available
   in this environment reject local PEM keys (`unsupported pem type`) and expect
   a KMS/signing-config/OIDC flow; use cosign in that supported pipeline, or use
   the openssl path for offline rehearsals.

Verify any bundle before publication or adoption:

```bash
./scripts/sign_release.sh --verify-only build/security/release
```

The verifier checks `SHA256SUMS`, both signatures, the manifest digest chain,
and per-artifact digests. It fails on tampering or a missing/renamed file.

## 6. CI, repository, and developer-secret rotation

- GitHub secrets/actions tokens/PATs/SSH keys: rotate at least every 90 days,
  on role change, and immediately on suspected exposure. Prefer OIDC short-lived
  credentials over long-lived secrets where the workflow supports it.
- Use environment protection rules for release/signing jobs; restrict which
  branches/tags may use signing secrets.
- Keep key files mode `0600`, use `umask 077` in scripts, and never echo key
  material. Temporary signing directories are removed on exit unless `--keep`
  is explicitly used (which prints a warning to delete them securely).
- Do not commit keys, certificates with private keys, or release bundles. The
  license gate scans source/manifests/lockfiles, and CI secret scanning
  (`.github/workflows/security-hardening.yml`, job `secret-scan`) runs gitleaks
  over the full history and the working tree with a content-pinned allowlist for
  non-secret fixtures; SARIF is redacted. Add a local pre-commit hook (gitleaks
  or `scripts/secret_scan.py`) if you want pre-push coverage; CI remains the
  gate.
- Dependency vulnerabilities: CI job `deps-scan` runs osv-scanner over all
  lockfiles and blocks on CRITICAL/HIGH (`scripts/osv_gate.py`), with SARIF
  output and fail-closed behavior on scanner errors. UNKNOWN/unmaintained
  advisories are reported, not silently ignored.
- Certificate expiry: CI job `cert-expiry` generates a lab PKI and gates leaf
  expiry at 30 days, with a self-test proving expired/expiring/wrong-CA cases
  fail. Rotation itself remains the manual/ops procedure in §3/§4.
- Revocation configuration: CI job `pki-revocation` checks that CRL references
  resolve to valid, current CRLs from the scan-root CA, that `http://` OCSP is
  rejected, and that enabling revocation checking without material fails. The
  lab PKI still has no revocation service; removal-from-trust remains the lab
  control (§4/§7).
- Rotate any key that appeared in a log, error message, test fixture, CI
  artifact, or historical commit. If it was in history, treat it as exposed:
  replace it, rewrite/reachability-review history with Parent approval, and
  follow section 7.

## 7. Emergency revocation and incident response

If a CA, leaf, or signing key is compromised or strongly suspected:

1. Contain: stop using the key/certificate, remove it from trust/signing, and
   revoke it if the PKI supports CRL/OCSP/revocation. For lab PKI without
   revocation, remove trust and reissue.
2. Reissue: new leafs/CA material as appropriate; re-sign affected release
   artifacts with a new key; invalidate old bundles, caches, and pinned
   fingerprints; publish a clear advisory with new fingerprints.
3. Assess: scope of use, exposure window, artifacts/signatures affected, clients
   not updated, and whether the key could sign/encrypt anything else.
4. Notify: security lead, release manager, platform/Node owners, and consumers
   per the incident process; preserve logs/evidence before cleanup.
5. Recover: rotate all related secrets (CI, registry, proxy, adjacent keys),
   verify with `--verify-only` and handshake tests, and document timeline/root
   cause/remediation.
6. Prevent: shorten key lifetimes, move to HSM/OIDC, add expiry/revocation
   monitoring, and add secret scanning/history checks.

Target containment for a confirmed key compromise is as fast as the operational
process allows; do not wait for the next scheduled rotation. Lab PKI has no
automatic revocation, so removal-from-trust is the available control.

## 8. Verification, records, and review

Run before rotation and after any incident:

```bash
make security                 # license self-test, SBOM, bounded fuzz, mTLS demo, dry-run signing
make test-mtls                # mTLS package tests (positive + negative paths)
make mtls-demo                # standalone handshake demo
./scripts/sign_release.sh --verify-only build/security/release-dryrun
./scripts/gen_certs.sh --check --out security/certs   # if a lab PKI exists
openssl x509 -in security/certs/gateway.crt -noout -dates -fingerprint -sha256
```

Phase 4 hardening (implemented 2026-12-29; workflow
`.github/workflows/security-hardening.yml`, jobs `secret-scan`,
`cert-expiry`, `pki-revocation`, `fuzz-long`, `deps-scan`): run the equivalent
local commands before rotation/after an incident and keep the job results with
the rotation record:

```bash
# Self-tests prove the gates fail closed (no tool/network needed beyond openssl).
python3 scripts/secret_scan.py --self-test
python3 scripts/cert_expiry_check.py --self-test
python3 scripts/pki_revocation_check.py --self-test
python3 scripts/osv_gate.py --self-test

# Expiry gate on a fresh lab PKI (90d leaves / 3650d CA, 30-day threshold).
bash scripts/gen_certs.sh --out build/security/certs --days 90 --ca-days 3650
python3 scripts/cert_expiry_check.py --paths build/security/certs --threshold-days 30

# CRL/OCSP/internal-CA configuration checks (lab PKI: no revocation service).
python3 scripts/pki_revocation_check.py --root .

# Longer bounded fuzz campaign (existing harness; still bounded, not exhaustive).
make fuzz-go FUZZ_TIME=10m FUZZ_TIMEOUT=90s
make fuzz-rust RUST_FUZZ_INPUTS=2000

# Optional workflow lint: actionlint .github/workflows/security-hardening.yml
```

CI additionally uploads redacted SARIF (secret scan, dependency scan) and the
expiry JSON summary as artifacts. Records should include: date/time, asset,
old/new fingerprint, validity window, overlap/grace window, approver,
deployment/verification evidence, rollback plan, removal date for old material,
and which hardening job/scan produced the evidence (job name, tool version,
threshold, self-test result). Review this runbook at least quarterly, before
each release, and after any key incident or trust-boundary change.

## 9. Limitations and non-claims

- This is a lab/ops PKI and a signing rehearsal path. It is not a production
  PKI/HSM, and it does not provide CRL/OCSP/revocation lists automatically.
- The CI hardening workflow's CRL/OCSP checks are configuration/CI checks only:
  no live revocation service, CRL/OCSP fetching, HSM, or production CA. Expiry
  checks cover lab/CI certificates, not a production inventory or external
  alerting. The longer fuzz campaign remains bounded (Go `-fuzztime`, fixed Rust
  input count); the Rust harness is not coverage-guided and has no corpus growth.
  Dependency scanning is point-in-time OSV with a CRITICAL/HIGH gate, not
  reachability, container, or license analysis.
- No production WAN, full-model FL, remote-plugin, or throughput/latency claims
  are made. Remote plugin remains post-v1.0 and mTLS-only.
- The bundled script uses openssl for offline signing. Cosign is supported in
  appropriate OIDC/KMS/signing-config pipelines; local PEM key behavior varies
  by cosign version and is not relied upon here.
- Rotation procedures must be adapted to the actual production CA/HSM, secret
  manager, and client trust-store distribution.
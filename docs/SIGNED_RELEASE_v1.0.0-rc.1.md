# Signed Release Record — Mohawk Fabric v1.0.0-rc.1

**Date:** 2026-12-28 (PST)
**Tag/commit:** `v1.0.0-rc.1` → `9a6076c552a4cb25e60195f4200b35d01f7eaebe`
**Release:** https://github.com/rwilliamspbg-ops/Mohawk-Fabric/releases/tag/v1.0.0-rc.1
**Signing mode:** persistent local EC P-256 key, openssl ECDSA-SHA256
**Status:** pre-release; not a KMS/HSM/OIDC-signed production release

This record documents the signatures and SBOMs attached to the
`v1.0.0-rc.1` GitHub release. The signed `manifest.json` and `SHA256SUMS` in
the release are authoritative; this file is the human-readable audit record.

## 1. Signing identity

| Field | Value |
| --- | --- |
| Tool | `openssl dgst -sha256` |
| Key algorithm | EC P-256, uncompressed public point |
| Certificate subject/issuer | `CN=Mohawk Fabric v1.0.0-rc.1 Release Signer, O=Sovereign Mohawk Proto LLC, C=US` |
| Serial | `6CD2F73BB77D570C45BF64292FC8A32A2D988FA4` |
| SHA-256 fingerprint | `B3:CB:33:04:B1:D5:07:B9:C7:09:52:EF:6A:C8:54:AC:AF:65:67:5A:C7:5C:A3:22:D2:3B:83:CB:90:E0:DF:D5` |
| Validity | 2026-12-28 15:54:11Z through 2027-12-28 15:54:11Z (365 days) |
| Extensions | `CA:FALSE`; critical `digitalSignature`; `codeSigning` EKU |
| Private key path | `~/.config/mohawk-fabric/keys/v1.0.0-rc.1-signing.key` (mode `0600`) |
| Private key attached? | No. The release contains only `signing.crt` and signatures. |
| Private key type | Unencrypted local PEM, not HSM/KMS; use a secret store/HSM/OIDC for `v1.0.0`/production |

The certificate is self-signed. Consumers should pin the SHA-256 fingerprint
above (or verify `signing.crt` against it). There is no public CA chain,
transparency-log entry, or revocation list for this pre-release key.

## 2. Signed manifest

`manifest.json` was created at `2026-12-28T15:54:16.858784+00:00` with:

- `schema`: `mohawk-fabric-release-manifest/v1`
- `version`: `1.0.0-rc.1`
- `commit`: `9a6076c552a4cb25e60195f4200b35d01f7eaebe`
- `mode`: `publish`
- `artifact_count`: `13`
- `sha256sums_sha256`: `f47f224378b1c9ea5dd90290aa5d697dd15ef88816560aca003545e53a3b0f33`
- `signing_cert_sha256`: `14febfb026f0179b0e6eaa95d4799381fd424994675432f7dfdafe3085612cdb`
- `signing_cert_fingerprint`: see §1

The 13 manifest artifacts are the 12 release artifacts plus `signing.crt`.
`SHA256SUMS` covers those 13 files. The release also carries the four metadata
files `SHA256SUMS`, `SHA256SUMS.sig`, `manifest.json`, and `manifest.json.sig`;
`signing.crt` is both an artifact and the signer certificate.

| Artifact | SHA-256 | Size |
| --- | --- | --- |
| `LICENSE` | `cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30` | 11,358 |
| `NOTICE` | `264305929faed4f5f4e87af2626ecd05361955277286bffa451cf753a8bf50ad` | 341 |
| `THIRD_PARTY_NOTICES.md` | `2695e5b1f601e89eda6503c0b3924133e8f8356c0cd09ba8988bb31e7a88352d` | 1,675 |
| `VERSION` | `92521fc3cbd964bdc9f584a991b89fddaa5754ed1cc96d6d42445338669c1305` | 5 |
| `clean-room.log` | `dcfc265f54a8cc9db472ce6f6d8968f7ca48628c89a63a987ff5fef5296252e5` | 17,984 |
| `mohawk-control-plane_1.0.0_linux_amd64.tar.gz` | `cb52dabe470e993129c30765bb830343e1c7e7b4ad6067f65e94a8445f546de6` | 6,191,370 |
| `mohawk-control-plane_1.0.0_linux_arm64.tar.gz` | `5f2a619774d479adfcc13acd6ef1924acec0565ed219a108620c997b74e41fe7` | 5,571,101 |
| `mohawk-fabric-core.cdx.json` | `1d6966cdcf1d1b3d8f6e90160cded1b87b0006cb4dd910746400757cf8e65882` | 199,341 |
| `mohawk-fabric-deployment-1.0.0.tar.gz` | `7bfbc4f34afcc534ea0388a85563f7bc7a70df413ddec4b1dc471e6e0889d3ea` | 45,147 |
| `mohawk-fabric-go.cdx.json` | `33366f8ec8ccbddf811f9fcac6ee66508e3c010974f59b57ee0164f3dadb3f91` | 1,395 |
| `mohawk-fabric-rust.cdx.json` | `992b73ca2770c3d49ee8dade669f2c525f3da06e02a6e13540e0d3125e1b939c` | 198,934 |
| `packaging-manifest.json` | `457c13bcfbfef3cd7a9040f5bc3659771884065dbdf15a866b5455a023215807` | 2,778 |
| `signing.crt` | `14febfb026f0179b0e6eaa95d4799381fd424994675432f7dfdafe3085612cdb` | 843 |

The GitHub release has 17 assets: the 13 manifest artifacts plus `SHA256SUMS`,
`SHA256SUMS.sig`, `manifest.json`, and `manifest.json.sig`.

## 3. SBOM

Generated from commit `9a6076c` with `python3 scripts/sbom.py all --version
1.0.0-rc.1`, validated with `scripts/sbom.py check`:

| File | Components | Root version | Purl commit |
| --- | --- | --- | --- |
| `mohawk-fabric-core.cdx.json` | 521 | `1.0.0-rc.1` | `9a6076c552a4cb25e60195f4200b35d01f7eaebe` |
| `mohawk-fabric-go.cdx.json` | 2 | `1.0.0-rc.1` | same |
| `mohawk-fabric-rust.cdx.json` | 520 | `1.0.0-rc.1` | same |
| **Total** | **1,043** | | |

These are CycloneDX 1.6 inventories of core Go/Rust dependencies. They are not
a vulnerability scan and do not cover model weights or the optional AGPL plugin
(the plugin remains a separate artifact/repository).

## 4. Verification evidence

From a fresh download of the GitHub release (17 assets):

- `scripts/sign_release.sh --verify-only .` → `VERIFY OK`, manifest reports
  13 artifacts, version `1.0.0-rc.1`, commit `9a6076c…`.
- `scripts/sbom.py check --dir sbom` → `ok (3 files, 1043 components)`.
- `grep -R "PRIVATE KEY"` over the release assets → no matches.
- The release manifest and certificate digest chain verify; tampered copies
  fail.

Reproduction:

```bash
gh release download v1.0.0-rc.1 -D rc1
cd rc1
/path/to/Mohawk-Fabric/scripts/sign_release.sh --verify-only .

mkdir -p sbom && cp *.cdx.json sbom/
python3 /path/to/Mohawk-Fabric/scripts/sbom.py check --dir sbom

openssl x509 -in signing.crt -noout -fingerprint -sha256 -subject -dates
```

Expected fingerprint: `B3:CB:33:04:B1:D5:07:B9:C7:09:52:EF:6A:C8:54:AC:AF:65:67:5A:C7:5C:A3:22:D2:3B:83:CB:90:E0:DF:D5`.

## 5. Key handling and rotation

The private key was generated locally on 2026-12-28, is mode `0600`, and is
stored outside the repository. It is an unencrypted local PEM key; it is not in
the release, not in git, and not in any CI secret. For `v1.0.0`/production,
move signing to a secret manager/HSM or a cosign/OIDC/KMS flow.

Rotation:

1. Generate a new key/certificate with a distinct subject/fingerprint.
2. Sign a new manifest/bundle with the new key.
3. Publish the new certificate/fingerprint and keep the old certificate
   available until consumers no longer rely on it.
4. Do not retroactively relabel old artifacts as signed by the new key.
5. If the key is compromised, follow `SECURITY_ROTATION.md` §7: stop using it,
   reissue/re-sign affected artifacts, invalidate old bundles, and publish an
   advisory with new fingerprints.

## 6. Limitations and non-claims

- This is a pre-release signed with a local, self-signed key. It is not a
  KMS/HSM/OIDC signature, a public-CA certificate, a transparency-log
  timestamp, or a revoked/revocable certificate.
- Final `v1.0.0` is not tagged or signed with a production key.
- Arm64 binaries are cross-built/ELF-checked but not executed.
- Real Gateway inference, sharded/multi-node execution, and mTLS wiring remain
  unclaimed (see the release notes).
- SBOMs are inventories, not vulnerability scans.
- The optional AF_XDP plugin remains a separate AGPL-3.0 repository/process and
  is not included in these core SBOMs/signatures.
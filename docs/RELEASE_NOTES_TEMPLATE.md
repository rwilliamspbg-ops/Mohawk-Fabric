# Release notes template — Mohawk Fabric v1.0.x

Copy this file to `docs/RELEASE_NOTES_<version>.md` (or the release's notes
field) and replace every `<...>` (including `1.0.x` with the actual version).
Do not publish until the release checklist is complete and the artifact digests match `release/<version>/SHA256SUMS`.

## Mohawk Fabric v1.0.x — <YYYY-MM-DD>

**Summary.** <One or two sentences: what ships — Apache-2.0 core, control plane,
packaging, and the honest state of Gateway/GUI/FL Beta.>

**License boundary.** Core Apache-2.0 (`LICENSE`, `NOTICE`). AF_XDP plugin is
AGPL-3.0-or-later, separate repository/process, optional, not bundled, not
installed by `install.sh`, and not part of this artifact. No model weights are
included.

## What's new

* <...>
* <...>

## Artifacts

| Artifact | SHA-256 | Target | Notes |
| --- | --- | --- | --- |
| `mohawk-control-plane_<version>_linux_amd64.tar.gz` | `<sha256>` | linux/amd64 | `bin/mohawk-control-plane` |
| `mohawk-control-plane_<version>_linux_arm64.tar.gz` | `<sha256>` | linux/arm64 | cross-built, ELF-checked |
| `mohawk-fabric-deployment-<version>.tar.gz` | `<sha256>` | all | K8s/Helm/compose/Dockerfile/installer/docs |
| `SHA256SUMS` | — | — | `sha256sum -c SHA256SUMS` |

Full manifest: `packaging-manifest.json` (commit, dirty flag, Go version, smoke
results, exclusions). Signatures/provenance: <D's signing output, if any>.

## Verification evidence

| Check | Command | Result |
| --- | --- | --- |
| Repo gates | `make verify` | <pass/fail, commit> |
| Release integrity | `make package-check` | <pass/fail> |
| Container smoke | `make docker-smoke` | `/health`, `/version`, healthcheck, non-root: <...> |
| Clean room | `make cleanroom` | <pass/fail, skips> |
| K8s dry-run | `kubectl apply --dry-run=client -f deploy/k8s/` | <...> |
| Helm render | `helm template mohawk deploy/helm/mohawk-fabric` | <...> |

## Scope and non-claims

* Local inference fabric control plane; no production WAN claim.
* FL Beta stays within its Beta scope (tiny/LoRA, 2–3 LAN clients, no
  plugin/WAN/full-model). <status: accepted / research-off / not rerun>
* The AF_XDP datapath is optional and AGPL-3.0; it is not required by core.
* No throughput, latency, or production-readiness numbers are claimed from tiny
  loopback or warm-build runs.
* Gateway/GUI/SDK status: <link to each workstream's evidence; do not assert
  completion that is not committed and verified>.

## Known limitations

* <...>
* <...>

## Upgrade / rollback

* Install: `./install.sh --tarball <artifact> --prefix <dir>` or
  `docker compose up --build`.
* Rollback: reinstall the previous tarball, or revert the image tag; the
  control plane holds no schema migrations in v1.0.x <verify before claiming>.
* Backups: <state what state exists; none for the skeleton control plane>.

## Sign-off

* Artifacts/checksums: Agent C (packaging)
* Security/SBOM/signing: Agent D
* Docs/contracts: Agent E
* Gateway/GUI: Agents A/B
* Parent/owner sign-off: <name, date>

## Appendix — clean-room commands

```sh
make verify
make package
make package-check
make docker-smoke
make cleanroom
python3 deploy/package.py check --release release/$(cat VERSION)
kubectl apply --dry-run=client -f deploy/k8s/
helm template mohawk deploy/helm/mohawk-fabric
```

Attach the log at `deploy/evidence/clean-room.log` (or the CI artifact) and
note any `SKIP` lines and why.
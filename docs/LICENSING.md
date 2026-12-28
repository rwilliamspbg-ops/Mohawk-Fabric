# Licensing

## Core (this repository)

Apache-2.0. See `LICENSE` and `NOTICE`. MIT-derived Ghostlink components, when
imported, preserve their upstream copyright and permission notices; the combined
core work is distributed under Apache-2.0.

## Plugin (separate repository)

AGPL-3.0-or-later. The plugin is not vendored, linked, or installed by default.
It is a separate process, separate release, and optional install. A bundle, if
offered, is a collection of separate signed artifacts, not a merged binary.

## Enforcement

- `scripts/check_core_licenses.py` scans source/manifests for AGPL/Affero and
  fails the build.
- CI builds core and plugin separately and produces an SBOM per artifact.
- Any new dependency must pass the license gate and SBOM review.
- Do not add an AGPL path to the core workspace. If a needed AGPL component is
  introduced, it must move to the plugin repository and be reviewed by counsel.

## Distribution

- Core: Apache-2.0, `LICENSE`, `NOTICE`, SBOM.
- Plugin: AGPL-3.0, license text, source offer, notices.
- Installer: core by default; `--with-afxd` downloads the separate plugin after
  checksum/SBOM/license notice.
- No relicensing of third-party code without permission and review.
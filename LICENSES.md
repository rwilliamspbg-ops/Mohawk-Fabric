# License matrix

## Mohawk Fabric core (this repository)

- License: **Apache-2.0**.
- Full text: `LICENSE`.
- Applies to core code, contract assets, SDK stubs, and documentation in this
  repository, except where a file carries a different upstream notice.
- MIT-derived Ghostlink components, when imported, remain under their upstream
  MIT terms; their copyright and permission notices are preserved. The combined
  core work is distributed under Apache-2.0.
- Third-party dependencies keep their own licenses. Generate and review an SBOM
  per release.

## mohawk-fabric-afxd (separate repository)

- License: **AGPL-3.0-or-later**.
- Full text: `LICENSE` in that repository.
- This core repository contains no AGPL code and must not link or vendor the
  plugin. The plugin is a separate process, separate release, and optional
  install.

## Distribution rules

- Core artifacts: Apache-2.0, with `LICENSE`, `NOTICE`, and SBOM.
- Plugin artifacts: AGPL-3.0, with source offer, license text, and notices.
- A bundle, if offered, is a collection of separate signed artifacts, not a
  merged binary.
- Do not relicense third-party code without permission and review.
- Any new dependency must pass `scripts/check_core_licenses.py` and the SBOM
  review before merge.
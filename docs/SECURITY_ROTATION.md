# Security rotation — 2026-12-28

A superseded Phase 1 import commit briefly included Ghostlink runtime key files.
That commit was removed from the current branch and tags, the exposed key was
replaced, and the repository was recreated so the old commit is no longer
reachable. The current branch contains no runtime key material; local key files
are untracked and mode `0600`.

The active root Ghostlink key was not the exposed value and was not changed.
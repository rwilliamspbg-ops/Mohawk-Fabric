# Security rotation — 2026-12-28

A superseded Phase 1 import commit briefly included Ghostlink runtime key files.
That commit was removed from the current branch and tags, and the exposed key was
replaced. Removing the old commit from GitHub requires deleting and recreating
the repository; that step is pending authorization of the GitHub `delete_repo`
scope. Until it completes, the old commit remains reachable by SHA. The current
branch contains no runtime key material; local key files are untracked and mode
`0600`.

The active root Ghostlink key was not the exposed value and was not changed.
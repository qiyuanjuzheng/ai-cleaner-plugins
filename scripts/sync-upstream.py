#!/usr/bin/env python3
"""Refresh the contract files this repository copies from ai-cleaner.

The schemas, the pack validator and the shared client templates are not owned here:
they are the contract the released app enforces, and the copies must match the ones on
`qiyuanjuzheng/ai-cleaner@main` byte for byte. A pack that passes a stale copy can be
rejected by the app (or the reverse), so the copies are refreshed by one command and
CI fails when they drift.

Usage: sync-upstream.py [--check] [--ref BRANCH]

    --check      compare only; exit 1 if any copy differs
    --ref BRANCH upstream branch to read (default: main, what the released app ships)
"""
import argparse
import re
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

UPSTREAM_REPO = "qiyuanjuzheng/ai-cleaner"
UPSTREAM_GIT = f"https://github.com/{UPSTREAM_REPO}.git"
RAW_HOST = "https://raw.githubusercontent.com"
REPO_ROOT = Path(__file__).resolve().parents[1]
# Every path is relative to the repository root and identical on both sides.
FILES = (
    "protocol/rules-v1.schema.json",
    "protocol/install-rules-v1.schema.json",
    "protocol/client-pack-v1.schema.json",
    "protocol/registry-v1.schema.json",
    "scripts/validate-client-pack.py",
    "clients/_order.json",
    "clients/_templates.json",
)


def fetch(url: str) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": "ai-cleaner-plugins-sync"})
    with urllib.request.urlopen(request, timeout=60) as response:
        return response.read()


def upstream_sha(ref: str) -> str:
    """Resolve the branch head with git rather than the REST API, which rate-limits per IP."""
    if not re.fullmatch(r"[A-Za-z0-9._/-]+", ref):
        raise ValueError(f"invalid branch name: {ref!r}")
    listing = subprocess.run(
        ["git", "ls-remote", "--", UPSTREAM_GIT, f"refs/heads/{ref}"], capture_output=True, text=True, check=True
    ).stdout
    sha = listing.split()[0] if listing.strip() else ""
    if not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise ValueError(f"could not resolve {UPSTREAM_REPO}@{ref} to a commit")
    return sha


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--check", action="store_true", help="compare only; exit 1 if any copy differs")
    parser.add_argument("--ref", default="main", help="upstream branch to read (default: main)")
    args = parser.parse_args()

    try:
        # Pin every file to one commit so a half-merged upstream cannot yield a mixed set.
        sha = upstream_sha(args.ref)
        upstream = {path: fetch(f"{RAW_HOST}/{UPSTREAM_REPO}/{sha}/{path}") for path in FILES}
    except (urllib.error.URLError, subprocess.CalledProcessError, ValueError) as error:
        detail = getattr(error, "code", None) or getattr(error, "stderr", None) or error
        print(f"could not read {UPSTREAM_REPO}@{args.ref}: {detail}", file=sys.stderr)
        return 2

    drift = []
    for path, data in upstream.items():
        local = REPO_ROOT / path
        if local.is_file() and local.read_bytes() == data:
            print(f"up to date  {path}")
            continue
        drift.append(path)
        if args.check:
            print(f"differs      {path}")
        else:
            local.parent.mkdir(parents=True, exist_ok=True)
            local.write_bytes(data)
            print(f"updated      {path}")

    where = f"{UPSTREAM_REPO}@{args.ref} ({sha[:12]})"
    if not drift:
        print(f"in sync with {where}")
        return 0
    if args.check:
        print(f"out of sync with {where}: {len(drift)} file(s) differ", file=sys.stderr)
        print("run `python3 scripts/sync-upstream.py` and commit the result", file=sys.stderr)
        return 1
    print(f"copied {len(drift)} file(s) from {where}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

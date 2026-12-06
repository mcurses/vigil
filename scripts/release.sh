#!/bin/sh
# A release is a reinstall of what is on main. The version bump commit and the
# notes file are the maintainer's, written before the run; the script only
# checks them, has the release commit read, and installs.
#
# The read: `git config vigil.releaseRead '<command>'` (local, never tracked)
# names a command that is given the commit's full sha, reviews exactly that
# commit and exits 0 only when the review left nothing that blocks a release.
# The script runs it and waits; without it the release says it goes out
# unread. A change after the read means a new run of this script.
# scripts/release-read-walk.sh is such a command: it lets a version-only
# commit on top of a read commit pass on that commit's read.
#
# Usage: scripts/release.sh <version> [--check]
set -eu

usage() {
    echo "usage: scripts/release.sh <version> [--check]" >&2
    exit 2
}

fail() {
    echo "release: $1" >&2
    exit 1
}

version=""
check=0
for arg in "$@"; do
    case "$arg" in
        --check) check=1 ;;
        -*) usage ;;
        *) [ -z "$version" ] || usage; version=$arg ;;
    esac
done
[ -n "$version" ] || usage

R=$(cd "$(dirname "$0")/.." && pwd -P)
cd "$R"

[ -z "$(git status --porcelain)" ] || fail "the working tree is not clean"

have=$(sed -n 's/^version = "\(.*\)"$/\1/p' pyproject.toml | head -n 1)
[ "$version" = "$have" ] || fail "$version is not pyproject's version $have"

notes="docs/releases/$version.md"
git ls-files --error-unmatch "$notes" >/dev/null 2>&1 ||
    fail "$notes is missing or not committed; write it with the batch"

[ "$(git rev-parse --abbrev-ref HEAD)" = "main" ] || fail "not on main"

if [ "$check" = 1 ]; then
    echo "release: $version ready to install on this Mac"
    exit 0
fi

sha=$(git rev-parse HEAD)
read_cmd=$(git config --get vigil.releaseRead || true)
if [ -n "$read_cmd" ]; then
    echo "release: reading $sha before the release (vigil.releaseRead); this waits for the review"
    sh -c "$read_cmd \"\$@\"" release-read "$sha" || fail "the read of $sha did not clear it; nothing installed"
    [ "$(git rev-parse HEAD)" = "$sha" ] && [ -z "$(git status --porcelain)" ] ||
        fail "the tree changed during the read of $sha; run the release again for a new read"
else
    echo "release: no read configured (git config vigil.releaseRead), so $sha goes out unread" >&2
fi

# every launcher imports vigil from the tool's lib/pythonX.Y/site-packages: a reinstall on another minor Python
# moves that folder and every job fails to start, so the reinstall keeps the minor the tool has
tool="$(uv tool dir)/vigil"
py=$(sed -n 's/^version_info = \([0-9]*\.[0-9]*\).*/\1/p' "$tool/pyvenv.cfg" 2>/dev/null | head -n 1)
out=$(uv tool install --reinstall ${py:+--python "$py"} "$R" 2>&1) || {
    printf '%s\n' "$out" >&2
    fail "uv tool install failed"
}
printf '%s\n' "$out" | tail -n 3

got=$(vigil --version 2>&1 | head -n 1) || true
[ "$got" = "vigil $version" ] || fail "installed copy says $got, not $version"

gone=$("$tool/bin/python" -I -c '
import os
from vigil import state, backend
for s in state.installed_specs():
    p = backend.launcher_path(s["project"], s["job"])
    r = backend.imported_root(p.read_text()) if p.exists() else None
    if r and not os.path.isdir(os.path.join(r, "vigil")):
        print("  " + s["project"] + "/" + s["job"], "imports from", r)')
[ -z "$gone" ] || fail "installed, but these launchers import vigil from a folder that no longer holds it, so their jobs
fail to start; \`vigil apply\` in each job's folder rewrites them:
$gone"

echo "release: vigil $version installed on this Mac"

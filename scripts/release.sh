#!/bin/sh
# vigil has no registry, no remote and no tags: its public form is the install
# on this Mac, so a release is a reinstall of what is on main. This script is
# what the suite's Releases page runs under the owner's login, unattended. The
# version bump commit and the notes file are the maintainer's, written before
# the run; the script only checks them and installs.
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

out=$(uv tool install --reinstall "$R" 2>&1) || {
    printf '%s\n' "$out" >&2
    fail "uv tool install failed"
}
printf '%s\n' "$out" | tail -n 3

got=$(vigil --version 2>&1 | head -n 1) || true
[ "$got" = "vigil $version" ] || fail "installed copy says $got, not $version"

echo "release: vigil $version installed on this Mac"

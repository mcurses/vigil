#!/bin/sh
# The read step for scripts/release.sh (git config vigil.releaseRead points here). It asks the gate command (git config
# vigil.releaseGate, local, never tracked; called as `<gate> vigil <sha>`) for the read of the release commit, or of the
# nearest earlier commit it differs from only in version-only files. That test is a mechanical diff of file names
# against a fixed list, never a judgement: pyproject.toml, src/vigil/__init__.py, docs/releases/*. Any other file
# that differs ends the walk.
set -u
sha=$1
gate=$(git config --get vigil.releaseGate) || { echo "read: no gate configured (git config vigil.releaseGate)"; exit 1; }
only_version() {  # every path between $1 and $2 is on the fixed list
    git diff --name-only "$1" "$2" -- | grep -vxE 'pyproject\.toml|src/vigil/__init__\.py|docs/releases/[^/]+' | grep -q . && return 1
    return 0
}
read=$sha
while p=$(git rev-parse -q --verify "$read^") && only_version "$p" "$read"; do read=$p; done
only_version "$read" "$sha" || { echo "read: $read..$sha changes more than the version and the release notes"; exit 1; }
[ "$read" = "$sha" ] || echo "read: $sha differs from $read only in the version and the release notes; asking for the read of $read"
sh -c "$gate \"\$@\"" release-read vigil "$read"; code=$?
if [ "$code" = 2 ] && [ "$read" != "$sha" ]; then  # a gate that reads only the checkout's head reads the head
    echo "read: the gate reads only the checkout's head; asking for the read of $sha itself"
    sh -c "$gate \"\$@\"" release-read vigil "$sha"; code=$?
fi
case $code in
    0) echo "read: cleared"; exit 0 ;;
    5) echo "read: the owner blocked it" ;;
    6) echo "read: the read is done and waits for the owner's ruling; run the release again after the answer" ;;
    3) echo "read: the read stopped, so it is no read" ;;
    4) echo "read: the read ended without a row for this commit" ;;
    2) echo "read: the checkout is not at the commit asked for, or the commit is unknown" ;;
    *) echo "read: the gate exited $code" ;;
esac
exit 1

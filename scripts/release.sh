#!/bin/sh
# Release one version: build the package from the current commit with the
# release version, archive it, tag that commit and push the tag.
#
# This is the only release entry point. `make deb` is a development build and
# no flag turns it into a release.
#
# The chain lives in this script rather than in a recipe body for one measured
# reason: make executes a recipe line that contains `$(MAKE)` even under `-n`,
# so a release target written that way would create and push the tag during a
# dry run. With the chain here, `make -n release` prints one line and executes
# nothing, and the rehearsal is an explicit flag instead of an accident.
#
# A release needs two conditions, and this script can enforce only the first:
#
#   1. VERSION holds the intended 0.x.y and that value is committed.
#   2. A human explicitly approved this release.
#
# The script proves that someone ran it, never who. Approval stays a human
# decision and is not machine-guaranteed.
#
# Usage: release.sh [--dry-run] [revision]
#
# The revision is the Debian packaging revision and defaults to 1: `0.x.y-1` is
# the first packaging of upstream `0.x.y`, and `-2` means the same upstream
# version repackaged because the packaging itself was wrong. It resets to 1
# whenever the upstream version changes. It is not a build number and not a
# release counter.
#
# --dry-run performs every read-only check, prints the exact commands that would
# run, and stops before the first irreversible step. It proves the conditions
# hold and the version is right; it proves nothing about whether the build
# succeeds or the push is accepted.

set -eu

script_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
project_dir=$(CDPATH= cd -- "$script_dir/.." && pwd)
cd "$project_dir"

# The package name is one fact, used by the dry-run text, the build and the
# archive call. Defining it once keeps the rehearsal from naming a different
# package than the real run.
PACKAGE=topsailai-weixin-failover

DRY_RUN=0
REVISION=1

while [ "$#" -gt 0 ]; do
    case "$1" in
        --dry-run)
            DRY_RUN=1
            shift
            ;;
        -h|--help)
            sed -n '2,40p' "$0" | sed 's/^# \{0,1\}//'
            exit 0
            ;;
        *)
            REVISION=$1
            shift
            ;;
    esac
done

fail() {
    echo "release: $*" >&2
    exit 1
}

# --- Refuse before acting ---------------------------------------------------
# Every check below runs before a single artifact is produced or a ref is
# created, so a wrong value is visible while it is still reversible.

case "$REVISION" in
    ''|*[!0-9]*)
        fail "REVISION [$REVISION] must be a positive integer"
        ;;
    0|0*)
        fail "REVISION [$REVISION] must be a non-zero integer without a leading zero, so a release sorts above every development build"
        ;;
esac

[ -f VERSION ] || fail "VERSION is missing from the repository root"
version=$(tr -d '[:space:]' < VERSION)
case "$version" in
    *[!0-9.]*|'')
        fail "VERSION holds [$version], not a 0.x.y product version"
        ;;
esac
case "$version" in
    *.*.*.*)
        fail "VERSION holds [$version], which has more than three components"
        ;;
esac

# A dirty tree means the artifacts would contain code that is not in the commit
# the tag points at, so the tag would name source that does not match the bytes.
if [ -n "$(git status --porcelain)" ]; then
    echo "release: the working tree is dirty; a release must be built from a commit" >&2
    git status --porcelain >&2
    exit 1
fi

# The tag must point at a commit that contains the released VERSION value.
head_version=$(git show "HEAD:VERSION" 2>/dev/null | tr -d '[:space:]') || \
    fail "HEAD does not contain VERSION; commit it before releasing"
if [ "$head_version" != "$version" ]; then
    fail "VERSION in the working tree [$version] differs from HEAD [$head_version]; commit the VERSION change first"
fi

release_version="$version-$REVISION"
release_tag="v$version"

# A tag is never moved, so an existing tag means this version is already
# released. Check if it points to HEAD (idempotent skip) or a different commit (refuse).
if [ -n "$(git tag --list "$release_tag")" ]; then
    tag_commit=$(git rev-list -n1 "$release_tag")
    head_commit=$(git rev-parse HEAD)
    if [ "$tag_commit" = "$head_commit" ]; then
        echo "release: tag [$release_tag] already points at HEAD; nothing to release"
        exit 0
    else
        fail "tag [$release_tag] exists but points at $tag_commit, not HEAD ($head_commit); a tag is never moved or duplicated, ship a new version instead"
    fi
fi

# The remote is checked as well as the local repository, because a tag pushed by
# another checkout is invisible locally and would collide on push.
remote_tag=$(git ls-remote --tags origin "refs/tags/$release_tag" 2>/dev/null | head -1)
if [ -n "$remote_tag" ]; then
    fail "tag [$release_tag] already exists on origin; a release is never retagged"
fi

commit=$(git rev-parse HEAD)
short_commit=$(git rev-parse --short HEAD)

# Print the version before creating the tag, so a wrong value is visible while
# it is still reversible.
echo
echo "  releasing:  $release_version"
echo "  tag:        $release_tag"
echo "  commit:     $commit"
echo "  revision:   $REVISION"
echo

if [ "$DRY_RUN" = "1" ]; then
    echo "  rehearsal only; nothing below this line is executed"
    echo "  would run: make clean"
    echo "  would run: make package PKG_VERSION=$release_version"
    echo "  would run: dpkg-deb --build --root-owner-group .tmp/deb/$PACKAGE dist/${PACKAGE}_${release_version}_all.deb"
    echo "  would run: dpkg-deb -f <package> Version  (expect $release_version)"
    echo "  would run: scripts/archive-artifacts.sh --deb-dir dist --archive-root ${RELEASE_ARCHIVE_ROOT:-/opt/artifacts} --project $PACKAGE"
    echo "  would run: git tag -a $release_tag -m release $version $commit"
    echo "  would run: git push origin $release_tag"
    echo "  would run: git ls-remote --tags origin refs/tags/$release_tag^{}"
    echo "  rehearsal complete; no tag was created and nothing was pushed"
    exit 0
fi

# --- Build the package from this commit -------------------------------------

# The release target clears the packaging output directory itself, even though
# `make clean` does too. The two are not redundant: this script must produce a
# package set that contains only what it just built, and it cannot assume the
# operator ran `make clean` first.
make --no-print-directory clean
make --no-print-directory package PKG_VERSION="$release_version"

mkdir -p dist
deb_file="dist/${PACKAGE}_${release_version}_all.deb"
echo "  building $deb_file"
dpkg-deb --build --root-owner-group ".tmp/deb/$PACKAGE" "$deb_file"
echo "  built $(du -h "$deb_file" | cut -f1) $deb_file"

# --- Verify the artifact tells the same story -------------------------------

deb_version=$(dpkg-deb -f "$deb_file" Version)
[ "$deb_version" = "$release_version" ] || \
    fail "the package reports [$deb_version], expected [$release_version]"
echo "  verified: package reports [$deb_version]"

# --- Archive the verified artifact ------------------------------------------
# After every check above has passed and before the first irreversible step
# (creating the tag). Archiving an unverified artifact is worse than not
# archiving: it gives a bad package the appearance of a record.
sh "$script_dir/archive-artifacts.sh" \
    --deb-dir "$project_dir/dist" \
    --archive-root "${RELEASE_ARCHIVE_ROOT:-/opt/artifacts}" \
    --project "$PACKAGE" || fail "archiving the release artifacts failed"

# --- Tag and push -----------------------------------------------------------

# Annotated, so the release record carries its own author, date and message and
# survives independently of the commit.
git tag -a "$release_tag" -m "release $version" "$commit"
echo "  created annotated tag [$release_tag] on [$commit]"

# A command named release that leaves the tag local has not released anything,
# because a local tag is invisible to every other checkout and to CI.
git push origin "$release_tag"

# Verify against the remote rather than the local ref, because a local-only tag
# is not a release whatever `git tag --list` says.
remote_tag=$(git ls-remote --tags origin "refs/tags/$release_tag" | awk '{print $1}')
[ -n "$remote_tag" ] || fail "tag [$release_tag] is not on the remote after pushing it"

echo "  verified: [$release_tag] is on origin at [$remote_tag]"
echo
echo "  released $release_version"

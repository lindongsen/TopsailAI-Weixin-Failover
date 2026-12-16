#!/bin/sh
# Archive verified Debian packages, so the exact artifact that was deployed can
# be found again after the build directory has been cleaned.
#
# A build directory is scratch space: `make clean` deletes it, and the next build
# overwrites what it held. An archive is a record. This script copies a verified
# package set out of the build directory into a path that no clean target
# reaches, and writes a manifest that answers two questions a version string
# cannot: which binary is this, and where did the repository stand when the
# archive was made.
#
# Usage:
#   archive-artifacts.sh --deb-dir <dir> --archive-root <abs-path> --project <name>
#                        [--payload-map <file>] [--dry-run]
#
# Exit codes:
#   0  archived, or already archived with identical content (idempotent)
#   1  refused or failed: bad argument, missing directory, no package, mixed
#      versions, content conflict, write failure
#   2  usage error: missing argument, unknown option
#
# Every check runs before anything is written, so a wrong invocation leaves no
# partial archive behind.
#
# Layout, identical in every project:
#   {archive-root}/{project}/{package-version}/{short-commit}/
#       *.deb
#       manifest.txt
#
# The version directory is the package's own Version field, not the VERSION
# file, so a development build and a release build of the same base version
# never share a directory.
#
# A content conflict is refused rather than overwritten. Two builds of one
# commit can differ -- a dirty tree and a clean tree produce different bytes
# under the same version -- and silently replacing the first with the second is
# exactly how a deployed artifact gets lost.

set -eu

usage() {
    echo "usage: $0 --deb-dir <dir> --archive-root <abs-path> --project <name> [--payload-map <file>] [--dry-run]" >&2
    exit 2
}

fail() {
    echo "error: $*" >&2
    exit 1
}

deb_dir=
archive_root=
project=
payload_map=
dry_run=0

while [ "$#" -gt 0 ]; do
    case "$1" in
        --deb-dir)
            [ "$#" -ge 2 ] || usage
            deb_dir=$2
            shift 2
            ;;
        --archive-root)
            [ "$#" -ge 2 ] || usage
            archive_root=$2
            shift 2
            ;;
        --project)
            [ "$#" -ge 2 ] || usage
            project=$2
            shift 2
            ;;
        --payload-map)
            [ "$#" -ge 2 ] || usage
            payload_map=$2
            shift 2
            ;;
        --dry-run)
            dry_run=1
            shift
            ;;
        -h|--help)
            usage
            ;;
        *)
            echo "error: unknown option [$1]" >&2
            usage
            ;;
    esac
done

# --- Self-checks -------------------------------------------------------------
# The script performs every check itself rather than trusting the caller. It can
# be invoked directly, so a Makefile prerequisite is not a guarantee.

# C1: the archive root must be given. A silent default would turn "forgot to
# pass it" into "archived somewhere nobody knows", which is the same as not
# archiving at all.
[ -n "$archive_root" ] || \
    fail "archive root is empty; pass --archive-root <absolute path>"

# C2: an absolute path, so the archive does not move with the caller's cwd.
case "$archive_root" in
    /*) ;;
    *) fail "archive root [$archive_root] must be an absolute path" ;;
esac

# C1b: the project name becomes one path component. A slash or a dot-dot would
# let it escape the archive root.
[ -n "$project" ] || fail "project name is empty; pass --project <name>"
case "$project" in
    */*|.|..) fail "project name [$project] must be a single path component" ;;
esac

# C4: the package directory must exist.
[ -n "$deb_dir" ] || fail "deb dir is empty; pass --deb-dir <dir>"
[ -d "$deb_dir" ] || fail "deb dir [$deb_dir] does not exist"

# C3: the archive must not live inside a git worktree. `git clean -xdf` deletes
# untracked files, so an archive inside the checkout is not an archive.
toplevel=$(git -C "$deb_dir" rev-parse --show-toplevel 2>/dev/null || true)
if [ -n "$toplevel" ]; then
    case "$archive_root" in
        "$toplevel"|"$toplevel"/*)
            fail "archive root [$archive_root] is inside the worktree [$toplevel]; git clean -xdf would delete it"
            ;;
    esac
fi

# C5: at least one package.
found=0
for f in "$deb_dir"/*.deb; do
    [ -e "$f" ] || continue
    found=1
done
[ "$found" -eq 1 ] || fail "no .deb found in [$deb_dir]"

# C6: every package in the directory must carry the same Version. A directory
# holding two versions is the state in which `dpkg -i *.deb` installs an
# unpredictable mix.
version=
for f in "$deb_dir"/*.deb; do
    [ -e "$f" ] || continue
    v=$(dpkg-deb -f "$f" Version 2>/dev/null || true)
    [ -n "$v" ] || fail "cannot read the Version field of [$f]"
    if [ -z "$version" ]; then
        version=$v
    elif [ "$version" != "$v" ]; then
        fail "mixed versions in [$deb_dir]: [$version] and [$v]; a directory holding two versions is what dpkg -i *.deb installs unpredictably"
    fi
done

# C7: HEAD must resolve, because the manifest records where the repository stood
# when the archive was made. It is named head_commit, not commit, because it is
# not the commit the package was built from: a build can happen on a dirty tree
# and the archive can run after further commits. The field that identifies the
# binary is payload_md5.
head_commit=$(git -C "$deb_dir" rev-parse HEAD 2>/dev/null || true)
[ -n "$head_commit" ] || fail "cannot resolve HEAD in [$deb_dir]"
short_commit=$(git -C "$deb_dir" rev-parse --short HEAD 2>/dev/null || true)
[ -n "$short_commit" ] || fail "cannot resolve the short commit in [$deb_dir]"

# C8: every package must be readable and hashable.
for f in "$deb_dir"/*.deb; do
    [ -e "$f" ] || continue
    [ -r "$f" ] || fail "cannot read [$f]"
    md5sum "$f" >/dev/null 2>&1 || fail "cannot compute the md5 of [$f]"
done

tree_state=clean
if [ -n "$(git -C "$deb_dir" status --porcelain 2>/dev/null || true)" ]; then
    tree_state=dirty
fi
# build_date is when the package set was produced, taken from the packages
# themselves. It is deliberately NOT the commit date: a commit can be hours or
# days older than the build, and rebuilding the same commit produces a new
# build date. Conflating the two made the field move whenever HEAD moved, so the
# same archived bytes reported a different "build date" on every re-run.
#
# The deb control carries no build-time field -- measured on this project:
# Build-Date, Build-Date-UTC, Built-At, Built-Date, Build-Time, Timestamp and
# Date are all empty -- so the file mtime is the only evidence available. The
# newest mtime in the set is used, because that is when the set was complete.
#
# The value is rendered in UTC explicitly. A format string that hardcodes a
# trailing Z while git renders the commit's own local timezone produces a
# timestamp that is wrong by the offset and looks authoritative.
#
# Inherent limitation: build_date is when this deb file was last written, not a
# build time recorded by the packager. A deb copied in from elsewhere keeps its
# original mtime only under `cp -p`, which is what the copy below uses; a plain
# `cp` would reset it to the copy time and the field would then describe the
# copy, not the build. There is no better source: the control file carries no
# build-time field on this project.
build_epoch=0
build_date=
for f in "$deb_dir"/*.deb; do
    [ -e "$f" ] || continue
    m=$(stat -c %Y "$f" 2>/dev/null || true)
    [ -n "$m" ] || fail "cannot read the mtime of [$f]"
    if [ "$m" -gt "$build_epoch" ]; then
        build_epoch=$m
        build_date=$(TZ=UTC date -d "@$m" +%Y-%m-%dT%H:%M:%SZ)
    fi
done
[ -n "$build_date" ] || fail "cannot determine the build date from [$deb_dir]"

# The commit date is a separate fact and keeps its own name. git renders it
# with the correct offset, so no format string is imposed on it.
commit_date=$(git -C "$deb_dir" show -s --format=%cd --date=iso-strict HEAD 2>/dev/null || true)
# archived_at is resolved after target_dir is known, because a re-run must reuse
# the timestamp already recorded there. See the Archive section.
archived_by=$(hostname 2>/dev/null || echo unknown)

# --- Payload lookup ----------------------------------------------------------
# The payload is the executable the package installs. Its md5 is the only field
# that answers "is this the binary that is running": two builds can share a
# version and even a byte size, and differ in a handful of bytes.
#
# A package that installs no executable (a skill-only or certificate-only
# package) has no payload, and that is a correct answer, not a gap. A package
# whose payload path is not yet known is recorded as `unknown` rather than
# guessed.

payload_path_for() {
    pkg=$1
    if [ -n "$payload_map" ] && [ -f "$payload_map" ]; then
        mapped=$(awk -F= -v k="$pkg" '$1==k {print substr($0, index($0,"=")+1); exit}' "$payload_map")
        if [ -n "$mapped" ]; then
            printf '%s' "$mapped"
            return 0
        fi
    fi
    case "$pkg" in
        topsailai)
            printf '%s' 'TopsailAI/src/topsailai/bin/topsailai'
            ;;
        topsailai-data)
            printf '%s' 'topsailai/bin/topsailai-data'
            ;;
        topsailai-scheduler)
            printf '%s' 'topsailai/bin/topsailai_scheduler'
            ;;
        topsailai-weixin-failover)
            # The package installs Python source rather than a compiled binary,
            # so the payload is the coordinator module: its md5 identifies the
            # shipped code the way a binary's md5 identifies the shipped bytes.
            printf '%s' 'opt/topsailai-weixin-failover/src/weixin_failover/coordinator.py'
            ;;
        agent-cluster-endpoint)
            printf '%s' 'opt/agent-cluster/bin/agent-cluster-endpoint'
            ;;
        agent-cluster-server)
            printf '%s' 'opt/agent-cluster/bin/agent-cluster-server'
            ;;
        agent-cluster-node)
            printf '%s' 'opt/agent-cluster/agent-clusterctl'
            ;;
        agent-cluster-provider-*)
            # The Provider package name carries its type as a suffix, so the
            # payload path is derived rather than matched literally. A future
            # agent-cluster-provider-<type> resolves without touching this case.
            provider_type=${pkg#agent-cluster-provider-}
            if [ -n "$provider_type" ]; then
                printf '%s' "opt/agent-cluster/providers/${provider_type}/agent-cluster-provider-${provider_type}"
            fi
            ;;
        *)
            printf '%s' ''
            ;;
    esac
}

payload_md5_for() {
    deb=$1
    path=$2
    [ -n "$path" ] || return 0
    if dpkg-deb -c "$deb" 2>/dev/null | awk '{print $6}' | grep -qx "./$path"; then
        dpkg-deb --fsys-tarfile "$deb" 2>/dev/null | tar -xO "./$path" 2>/dev/null | md5sum | awk '{print $1}'
    fi
}

# --- Archive -----------------------------------------------------------------

target_dir="$archive_root/$project/$version/$short_commit"

# archived_at means "when this package set was first archived", not "when this
# script last ran". Reusing the recorded value is what makes a re-run produce a
# byte-identical manifest, so the comparison below can leave the file untouched.
# Without this, every run wrote a new timestamp, the comparison never matched,
# and the manifest was rewritten on every invocation -- which made the
# "unchanged" branch dead code and its comment a lie.
archived_at=
if [ -e "$target_dir/manifest.txt" ]; then
    archived_at=$(awk -F= '$1=="archived_at" {print substr($0, index($0,"=")+1); exit}' "$target_dir/manifest.txt")
fi
[ -n "$archived_at" ] || archived_at=$(date -u +%Y-%m-%dT%H:%M:%SZ)

if [ "$dry_run" -eq 1 ]; then
    echo "dry run: would archive [$deb_dir] to [$target_dir]"
    for f in "$deb_dir"/*.deb; do
        [ -e "$f" ] || continue
        echo "  $(basename "$f")"
    done
    exit 0
fi

mkdir -p "$target_dir" || fail "cannot create [$target_dir]"

for f in "$deb_dir"/*.deb; do
    [ -e "$f" ] || continue
    base=$(basename "$f")
    target="$target_dir/$base"
    if [ -e "$target" ]; then
        src_md5=$(md5sum "$f" | awk '{print $1}')
        dst_md5=$(md5sum "$target" | awk '{print $1}')
        if [ "$src_md5" = "$dst_md5" ]; then
            echo "  already archived (identical): $target"
            continue
        fi
        fail "content conflict at [$target]: archived [$dst_md5] differs from source [$src_md5]; refusing to overwrite a recorded artifact"
    fi
    cp -p "$f" "$target" || fail "cannot copy [$f] to [$target]"
    echo "  archived: $target"
done

# --- Manifest ----------------------------------------------------------------
# Written to a temporary name first, so a re-run that produces identical content
# leaves the existing manifest untouched and its mtime intact.

manifest_new="$target_dir/.manifest.txt.new"
{
    echo "# archive manifest"
    echo "project=$project"
    echo "package_version=$version"
    echo "head_commit=$head_commit"
    echo "head_commit_note=the HEAD at archive time, not necessarily the commit the package was built from; use payload_md5 to identify the binary"
    echo "short_commit=$short_commit"
    echo "tree_state=$tree_state"
    echo "build_date=$build_date"
    echo "commit_date=$commit_date"
    echo "archived_at=$archived_at"
    echo "archived_by=$archived_by"
    echo "archive_root=$archive_root"
    for f in "$deb_dir"/*.deb; do
        [ -e "$f" ] || continue
        base=$(basename "$f")
        pkg=$(dpkg-deb -f "$f" Package 2>/dev/null || true)
        pkg_version=$(dpkg-deb -f "$f" Version 2>/dev/null || true)
        size=$(wc -c < "$f" | tr -d ' ')
        md5=$(md5sum "$f" | awk '{print $1}')
        payload_path=$(payload_path_for "$pkg")
        if [ -n "$payload_path" ]; then
            payload_md5=$(payload_md5_for "$f" "$payload_path")
            if [ -z "$payload_md5" ]; then
                payload_path=unknown
            fi
        else
            payload_path=unknown
            payload_md5=
        fi
        echo
        echo "[package]"
        echo "file=$base"
        echo "package=$pkg"
        echo "version=$pkg_version"
        echo "size=$size"
        echo "md5=$md5"
        echo "payload_path=$payload_path"
        echo "payload_md5=$payload_md5"
    done
} > "$manifest_new" || fail "cannot write [$manifest_new]"

manifest="$target_dir/manifest.txt"
if [ -e "$manifest" ] && cmp -s "$manifest_new" "$manifest"; then
    rm -f "$manifest_new"
    echo "  manifest unchanged: $manifest"
else
    mv "$manifest_new" "$manifest" || fail "cannot write [$manifest]"
    echo "  manifest written: $manifest"
fi

echo "archived [$project] version [$version] commit [$short_commit] to [$target_dir]"

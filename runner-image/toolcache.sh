#!/bin/bash

# Copyright (c) 2026 Mechemsi. All rights reserved.
# Licensed under the MIT License. See LICENSE file in the project root.

# A private toolcache per runner over the shared one.
#
# setup-go, setup-node and the other setup-* actions install a missing version
# with @actions/tool-cache, which deletes the version's folder and copies it
# again. In a toolcache shared by parallel runners, the jobs of one workflow run
# that all miss a new release delete the copy another job is already using:
# nordftp2's lint, build and sca failed with `Command failed:  version` and
# `go: command not found` while four jobs installed Go 1.26.12 at once
# (2026-12-12, runner-pve3).
#
# Each runner therefore gets its own toolcache, a folder under the host-mounted
# /opt/hostedtoolcache (the runner mounts the tools directory into container
# jobs, so the Docker daemon must see it). Every completed shared version is
# hard-linked into it: real files inside the mounted tree, nothing to download,
# and a shared folder deleted later leaves the linked files in place. A version
# a job installs stays private until the job ends; on runners whose toolcache
# outlives them, the job-completed hook then publishes it with a rename, so the
# shared cache only ever holds whole copies.
#
#   toolcache.sh link SHARED PRIVATE     at startup, before the agent runs
#   toolcache.sh publish SHARED PRIVATE  at the end of the job
#   toolcache.sh sweep ROOT              remove private caches of runners that
#                                        are gone (their lock is free)
#   toolcache.sh                         the job-completed hook (ACTIONS_RUNNER_HOOK_JOB_COMPLETED):
#                                        publish RORCH_PRIVATE_TOOLCACHE into RORCH_SHARED_TOOLCACHE,
#                                        never failing the job it follows

set -euo pipefail

# SHARED/<tool>/<version>/<arch> hard-linked into PRIVATE (a copy where links
# are refused), with the .complete marker the setup actions look for and a
# .rorch-linked marker so publish leaves it alone. A partial shared copy (no
# marker) is left out.
link_shared() {
    local shared="$1" private="$2" marker rel
    mkdir -p -- "$private"
    [[ -d "$shared" ]] || return 0
    while IFS= read -r -d '' marker; do
        rel="${marker#"$shared"/}"
        rel="${rel%.complete}"
        [[ -d "$shared/$rel" && ! -L "$shared/$rel" && ! -e "$private/$rel" ]] || continue
        mkdir -p -- "$(dirname -- "$private/$rel")"
        if ! cp -al -- "$shared/$rel" "$private/$rel" 2>/dev/null; then
            rm -rf -- "${private:?}/$rel"
            cp -a --reflink=auto -- "$shared/$rel" "$private/$rel" || { rm -rf -- "${private:?}/$rel"; continue; }
        fi
        touch -- "$private/$rel.rorch-linked" "$private/$rel.complete"
    done < <(find "$shared" -mindepth 3 -maxdepth 3 -name '*.complete' -path "$shared/[!.]*" -print0)
}

# Private caches whose runner is gone: each runner holds an exclusive flock on
# ROOT/<name>.lock for its lifetime (taken before the file gets that name), so
# a lock we can take is an abandoned one. A cache that cannot be removed (a
# container job left root-owned files) keeps its lock file for the next try and
# never stops a runner from starting.
sweep() {
    local root="$1" lock
    [[ -d "$root" ]] || return 0
    for lock in "$root"/*.lock; do
        [[ -f "$lock" ]] || continue
        (
            exec 7<>"$lock" && flock -n 7 || exit 0
            dir="${lock%.lock}"
            if rm -rf -- "$dir" 2>/dev/null || sudo -n rm -rf -- "$dir" 2>/dev/null; then
                rm -f -- "$lock"
            else
                echo "WARN: stale private toolcache not removed: $dir" >&2
            fi
        ) || true
    done
    # hidden lock files of runners that died between open and rename
    find "$root" -maxdepth 1 -name '.*.lock.new' -mmin +60 -delete 2>/dev/null || true
}

# Every version this runner installed itself (a real folder with its marker)
# that the shared cache lacks: copied next to its place, then renamed into it
# under the shared cache's lock, marker last.
publish() {
    local shared="$1" private="$2" marker rel failed=0
    [[ -d "$private" && -d "$shared" ]] || return 0
    while IFS= read -r -d '' marker; do
        rel="${marker#"$private"/}"
        rel="${rel%.complete}"
        [[ -d "$private/$rel" && ! -L "$private/$rel" && ! -f "$private/$rel.rorch-linked" && ! -f "$shared/$rel.complete" ]] || continue
        publish_one "$shared" "$private" "$rel" || failed=1
    done < <(find "$private" -mindepth 3 -maxdepth 3 -name '*.complete' -print0)
    return "$failed"
}

# Each step checked: the hook runs it under `||`, where `set -e` does not apply.
publish_one() {
    local shared="$1" private="$2" rel="$3" dest tmp
    dest="$shared/$rel"
    mkdir -p -- "$(dirname -- "$dest")" || return 1
    tmp=$(mktemp -d -- "$(dirname -- "$dest")/.publish.XXXXXX") && [[ -d "$tmp" ]] || return 1
    if cp -a -- "$private/$rel" "$tmp/copy"; then
        (
            exec 9<"$shared" && flock -x 9 || exit 1
            [[ -f "$dest.complete" ]] && exit 0
            # a folder without its marker is an install that never finished (an
            # older image writing here directly): nobody can be using it
            if [[ -e "$dest" || -L "$dest" ]]; then rm -rf -- "$dest" || exit 1; fi
            mv -T -- "$tmp/copy" "$dest" && touch -- "$dest.complete" || exit 1
            echo "==> Published to the shared toolcache: $rel"
        ) || { rm -rf -- "$tmp"; return 1; }
    else
        rm -rf -- "$tmp"
        return 1
    fi
    rm -rf -- "$tmp"
}

case "${1:-}" in
    link) link_shared "${2:?shared toolcache}" "${3:?private toolcache}" ;;
    publish) publish "${2:?shared toolcache}" "${3:?private toolcache}" ;;
    sweep) sweep "${2:?private toolcache root}" ;;
    "")
        publish "${RORCH_SHARED_TOOLCACHE:?}" "${RORCH_PRIVATE_TOOLCACHE:?}" ||
            echo "WARN: toolcache not published; the next job downloads it again" ;;
    *) echo "usage: toolcache.sh link|publish SHARED PRIVATE, or sweep ROOT" >&2; exit 2 ;;
esac

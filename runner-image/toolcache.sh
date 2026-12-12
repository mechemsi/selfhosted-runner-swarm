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
# Each runner therefore gets its own toolcache. Every completed version of the
# shared cache is linked into it, so nothing is downloaded twice; a version a
# job installs stays private until the job ends, and the job-completed hook then
# publishes it with a rename, so the shared cache only ever holds whole copies.
#
#   toolcache.sh link SHARED PRIVATE     at startup, before the agent runs
#   toolcache.sh publish SHARED PRIVATE  at the end of the job
#   toolcache.sh                         the job-completed hook (ACTIONS_RUNNER_HOOK_JOB_COMPLETED):
#                                        publish RORCH_PRIVATE_TOOLCACHE into RORCH_SHARED_TOOLCACHE,
#                                        never failing the job it follows

set -euo pipefail

# PRIVATE/<tool>/<version>/<arch> -> SHARED/..., with the .complete marker the
# setup actions look for. A partial shared copy (no marker) is left out.
link_shared() {
    local shared="$1" private="$2" marker rel
    mkdir -p -- "$private"
    [[ -d "$shared" ]] || return 0
    while IFS= read -r -d '' marker; do
        rel="${marker#"$shared"/}"
        rel="${rel%.complete}"
        [[ -d "$shared/$rel" && ! -L "$shared/$rel" ]] || continue
        if [[ -L "$private/$rel" ]]; then  # a link into another revision's cache is replaced
            [[ "$(readlink -- "$private/$rel")" == "$shared/$rel" ]] && continue
            rm -f -- "$private/$rel"
        elif [[ -e "$private/$rel" ]]; then
            continue
        fi
        mkdir -p -- "$(dirname -- "$private/$rel")"
        ln -s -- "$shared/$rel" "$private/$rel"
        touch -- "$private/$rel.complete"
    done < <(find "$shared" -mindepth 3 -maxdepth 3 -name '*.complete' -path "$shared/[!.]*" -print0)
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
        [[ -d "$private/$rel" && ! -L "$private/$rel" && ! -f "$shared/$rel.complete" ]] || continue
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
    "")
        publish "${RORCH_SHARED_TOOLCACHE:?}" "${RORCH_PRIVATE_TOOLCACHE:?}" ||
            echo "WARN: toolcache not published; the next job downloads it again" ;;
    *) echo "usage: toolcache.sh link|publish SHARED PRIVATE" >&2; exit 2 ;;
esac

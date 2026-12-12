#!/usr/bin/env bash

# Copyright (c) 2026 Mechemsi. All rights reserved.
# Licensed under the MIT License. See LICENSE file in the project root.

# toolcache.sh without the image: runners link the shared cache, install a new
# version privately, and publish it at the same time. No runner ever sees
# another runner's copy disappear, and the shared cache ends with one whole copy.
#
#   bash runner-image/test-toolcache-private.sh

set -euo pipefail

script="$(cd "$(dirname "$0")" && pwd)/toolcache.sh"
root="$(mktemp -d)"
trap 'rm -rf "$root"' EXIT
shared="$root/shared"

# The shared cache holds a complete Go and an install that never finished.
mkdir -p "$shared/go/1.26.11/x64/bin" "$shared/go/1.26.12/x64"
echo old > "$shared/go/1.26.11/x64/bin/go"
touch "$shared/go/1.26.11/x64.complete" "$shared/go/1.26.12/x64/partial"

install() {  # what @actions/tool-cache does: delete the folder, copy, mark complete
    local cache="$1" version="$2" i
    rm -rf "$cache/go/$version/x64" "$cache/go/$version/x64.complete"
    mkdir -p "$cache/go/$version/x64/bin"
    for i in $(seq 1 200); do echo "$version" > "$cache/go/$version/x64/f$i"; done
    echo "$version" > "$cache/go/$version/x64/bin/go"
    touch "$cache/go/$version/x64.complete"
}

for r in a b c d; do
    bash "$script" link "$shared" "$root/$r"
    test ! -L "$root/$r/go/1.26.11/x64"  # real files: a container job mounts only this folder
    test "$(stat -c %i "$root/$r/go/1.26.11/x64/bin/go")" = "$(stat -c %i "$shared/go/1.26.11/x64/bin/go")"
    test -f "$root/$r/go/1.26.11/x64.complete" -a -f "$root/$r/go/1.26.11/x64.rorch-linked"
    test ! -e "$root/$r/go/1.26.12"  # unfinished: not linked, the job installs it
done

# Four jobs install 1.26.12 at once, each in its own cache, while using it.
for r in a b c d; do install "$root/$r" 1.26.12 & done
wait
for r in a b c d; do test "$(cat "$root/$r/go/1.26.12/x64/bin/go")" = 1.26.12; done

# They publish at once (the job-completed hook reads the environment).
for r in a b c d; do
    RORCH_SHARED_TOOLCACHE="$shared" RORCH_PRIVATE_TOOLCACHE="$root/$r" bash "$script" &
done
wait
test -f "$shared/go/1.26.12/x64.complete"
test ! -e "$shared/go/1.26.12/x64/partial"
test "$(find "$shared/go/1.26.12/x64" -type f | wc -l)" = 201
test -z "$(find "$shared" -name '.publish.*')"
test "$(cat "$shared/go/1.26.11/x64/bin/go")" = old  # a linked version is never copied back

# The next runner links the published copy.
bash "$script" link "$shared" "$root/e"
test "$(stat -c %i "$root/e/go/1.26.12/x64/bin/go")" = "$(stat -c %i "$shared/go/1.26.12/x64/bin/go")"

# A legacy writer deleting and recopying a shared version does not touch the
# files a runner already linked.
rm -rf "$shared/go/1.26.11/x64"
test "$(cat "$root/a/go/1.26.11/x64/bin/go")" = old

# Publishing again changes nothing.
before="$(stat -c %i "$shared/go/1.26.12/x64")"
bash "$script" publish "$shared" "$root/a"
test "$(stat -c %i "$shared/go/1.26.12/x64")" = "$before"

# The hook never fails the job it follows.
RORCH_SHARED_TOOLCACHE="$root/missing" RORCH_PRIVATE_TOOLCACHE="$root/a" bash "$script"
mkdir -p "$root/broken" "$root/f/go/9.9.9/x64" && touch "$root/broken/go" "$root/f/go/9.9.9/x64.complete"
out=$(RORCH_SHARED_TOOLCACHE="$root/broken" RORCH_PRIVATE_TOOLCACHE="$root/f" bash "$script" 2>/dev/null)
grep -q "^WARN: toolcache not published" <<< "$out"

# The sweep removes the caches of runners that are gone, never a live one.
pr="$root/private"
mkdir -p "$pr/live.x" "$pr/gone.x"
touch "$pr/gone.x.lock"
exec 8>"$pr/live.x.lock"
flock -x 8
bash "$script" sweep "$pr"
test -d "$pr/live.x" -a ! -e "$pr/gone.x" -a ! -e "$pr/gone.x.lock"
exec 8>&-
bash "$script" sweep "$pr"
test ! -e "$pr/live.x"

# A cache it cannot remove keeps its lock file and does not fail the sweep.
mkdir -p "$pr/stuck.x/ro"
touch "$pr/stuck.x/ro/f" "$pr/stuck.x.lock"
chmod a-w "$pr/stuck.x/ro"
if [[ "$(id -u)" != 0 ]] && ! sudo -n true 2>/dev/null; then
    bash "$script" sweep "$pr" 2>/dev/null
    test -f "$pr/stuck.x.lock"
fi
chmod u+w "$pr/stuck.x/ro"
bash "$script" sweep "$pr"
test ! -e "$pr/stuck.x" -a ! -e "$pr/stuck.x.lock"

echo "private toolcache: ok"

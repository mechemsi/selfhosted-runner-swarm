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
    test "$(readlink "$root/$r/go/1.26.11/x64")" = "$shared/go/1.26.11/x64"
    test -f "$root/$r/go/1.26.11/x64.complete"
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

# The next runner links the published copy; a stale link to another revision is replaced.
mkdir -p "$root/e/go/1.26.12" "$root/other"
ln -s "$root/other" "$root/e/go/1.26.12/x64"
bash "$script" link "$shared" "$root/e"
test "$(readlink "$root/e/go/1.26.12/x64")" = "$shared/go/1.26.12/x64"

# Publishing again changes nothing.
before="$(stat -c %i "$shared/go/1.26.12/x64")"
bash "$script" publish "$shared" "$root/a"
test "$(stat -c %i "$shared/go/1.26.12/x64")" = "$before"

# The hook never fails the job it follows.
RORCH_SHARED_TOOLCACHE="$root/missing" RORCH_PRIVATE_TOOLCACHE="$root/a" bash "$script"
mkdir -p "$root/broken" "$root/f/go/9.9.9/x64" && touch "$root/broken/go" "$root/f/go/9.9.9/x64.complete"
out=$(RORCH_SHARED_TOOLCACHE="$root/broken" RORCH_PRIVATE_TOOLCACHE="$root/f" bash "$script" 2>/dev/null)
grep -q "^WARN: toolcache not published" <<< "$out"

echo "private toolcache: ok"

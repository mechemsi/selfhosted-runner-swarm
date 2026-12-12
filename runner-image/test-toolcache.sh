#!/usr/bin/env bash

# Copyright (c) 2026 Mechemsi. All rights reserved.
# Licensed under the MIT License. See LICENSE file in the project root.

set -euo pipefail

docker run --rm -i --tmpfs /opt/hostedtoolcache --entrypoint bash "${1:?Runner image is required}" -se <<'EOF'
set -euo pipefail

version="$(node -p 'process.versions.node')"
staged="/opt/toolcache-staging/node/${version}/x64"
legacy="/opt/hostedtoolcache/node/${version}/x64"
package=lib/node_modules/npm/node_modules/cross-spawn/package.json
cross_spawn() {
    node -p 'require(process.argv[1]).version' "${1}/${package}"
}

# setup-node marks a stock installation complete after extracting it.
mkdir -p "${legacy}"
curl -fsSL "https://nodejs.org/dist/v${version}/node-v${version}-linux-x64.tar.xz" \
    | tar -xJ --strip-components=1 -C "${legacy}"
touch "${legacy}.complete" "${legacy}/stock-only"
stock="$(cross_spawn "${legacy}")"
echo "Stock cache cross-spawn: ${stock}"

# Run the entrypoint through startup with a stand-in for GitHub registration.
cd "$(mktemp -d)"
chown runner:runner .
cat > run.sh <<'RUNNER'
#!/bin/sh
set -eu
test "${RUNNER_TOOL_CACHE}" = "${AGENT_TOOLSDIRECTORY}"
test "${RUNNER_TOOL_CACHE}" = "${RORCH_PRIVATE_TOOLCACHE}"
test "${ACTIONS_RUNNER_HOOK_JOB_COMPLETED}" = /usr/local/bin/rorch-toolcache.sh
test -w "${RUNNER_TOOL_CACHE}/node"
case "${RUNNER_TOOL_CACHE}" in /opt/hostedtoolcache/.rorch-private/*) ;; *) exit 1 ;; esac
test "$(stat -c %a "${RUNNER_TOOL_CACHE}")" = 755
test -f "${RUNNER_TOOL_CACHE}.lock"
for marker in "${RORCH_SHARED_TOOLCACHE}"/node/*/x64.complete; do
    rel="${marker#"${RORCH_SHARED_TOOLCACHE}"/}"
    test -f "${RUNNER_TOOL_CACHE}/${rel}"
    test -f "${RUNNER_TOOL_CACHE}/${rel%.complete}.rorch-linked"
    # a hard link, or a copy where the kernel refuses one (protected_hardlinks:
    # this test leaves root-owned files in the shared cache)
    cmp "${RUNNER_TOOL_CACHE}/${rel%.complete}/bin/node" "${marker%.complete}/bin/node"
done
# A container job mounts only this folder: a copy of it alone must still run Node.
alone="$(mktemp -d)"
cp -a "${RUNNER_TOOL_CACHE}/." "${alone}/"
"${alone}"/node/*/x64/bin/node --version
rm -rf "${alone}"
printf '%s\n' "${RORCH_SHARED_TOOLCACHE}" > toolcache-root
RUNNER
chmod 0755 run.sh
export RORCH_JIT_CONFIG=test RORCH_NO_DOCKER=1 RUNNER_NAME=toolcache-test
/entrypoint.sh
cache_root="$(cat toolcache-root)"
cached="${cache_root}/node/${version}/x64"
test -f "${legacy}/stock-only"
test "$(cross_spawn "${legacy}")" = "${stock}"

# A completed stock entry inside this revision's cache still needs repair.
rm -rf "${cached:?}"
cp -a "${legacy}" "${cached}"
test -f "${cached}.complete"
/entrypoint.sh

actual="$(cross_spawn "${cached}")"
expected="$(cross_spawn "${staged}")"
echo "Warmed cache cross-spawn: ${actual} (expected ${expected})"
test "${actual}" = "${expected}"
printf '7.1.0\n%s\n' "${actual}" | sort -V -C
test ! -e "${cached}/stock-only"
test -f "${cached}.complete"
test "$(PATH="${cached}/bin:${PATH}" npm --version)" = "$(npm --version)"

touch "${cached}/current-only"
/entrypoint.sh
test -f "${cached}/current-only"

# A second image stages the same Node version with a different npm revision.
mv "${staged}" "${staged}.original"
cp -a "${legacy}" "${staged}"
printf '%s\n' stock-revision > "${staged}/.rorch-revision"
/entrypoint.sh
test -f "${cached}/current-only" || {
    echo "Starting another revision replaced the first runner's cached Node"
    exit 1
}
test "$(cross_spawn "${cached}")" = "${expected}"
other_root="$(cat toolcache-root)"
test "${other_root}" != "${cache_root}"
other_cached="${other_root}/node/${version}/x64"
test -f "${other_cached}.complete"
test "$(cross_spawn "${other_cached}")" = "${stock}"

mv "${staged}" "${staged}.alternate"
mv "${staged}.original" "${staged}"
/entrypoint.sh
test "$(cat toolcache-root)" = "${cache_root}"
test -f "${cached}/current-only"
test "$(cross_spawn "${other_cached}")" = "${stock}"

# Reject linked cache parents before touching either revision.
assert_link_rejected() {
    local path="$1" target="$2" startup_log
    mv "${path}" "${path}.original"
    ln -s "${target}" "${path}"
    if startup_log=$(/entrypoint.sh 2>&1); then
        echo "Startup accepted a symlink at ${path}"
        return 1
    fi
    printf '%s\n' "${startup_log}"
    grep -Fxq "ERROR: Unsafe toolcache directory: ${path}" <<< "${startup_log}"
    test -f "${other_cached}.complete"
    test "$(cross_spawn "${other_cached}")" = "${stock}"
    unlink "${path}"
    mv "${path}.original" "${path}"
}

assert_link_rejected "${cache_root}" "${other_root}"
assert_link_rejected "${cache_root}/node" "${other_root}/node"
assert_link_rejected "${cached%/x64}" "${other_cached%/x64}"
/entrypoint.sh
test -f "${cached}/current-only"
EOF

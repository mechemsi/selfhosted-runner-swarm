#!/usr/bin/env bash

# Copyright (c) 2026 Mechemsi. All rights reserved.
# Licensed under the MIT License. See LICENSE file in the project root.

set -euo pipefail

docker run --rm -i --tmpfs /opt/hostedtoolcache --entrypoint bash "${1:?Runner image is required}" -se <<'EOF'
set -euo pipefail

version="$(node -p 'process.versions.node')"
staged="/opt/toolcache-staging/node/${version}/x64"
cached="/opt/hostedtoolcache/node/${version}/x64"
package=lib/node_modules/npm/node_modules/cross-spawn/package.json
cross_spawn() {
    node -p 'require(process.argv[1]).version' "${1}/${package}"
}

# setup-node marks a stock installation complete after extracting it.
mkdir -p "${cached}"
curl -fsSL "https://nodejs.org/dist/v${version}/node-v${version}-linux-x64.tar.xz" \
    | tar -xJ --strip-components=1 -C "${cached}"
touch "${cached}.complete"
echo "Stock cache cross-spawn: $(cross_spawn "${cached}")"
touch "${cached}/stock-only"

# Run the entrypoint through startup with a stand-in for GitHub registration.
cd "$(mktemp -d)"
chmod 0755 .
printf '#!/bin/sh\nexit 0\n' > run.sh
chmod 0755 run.sh
export RORCH_JIT_CONFIG=test RORCH_NO_DOCKER=1 RUNNER_NAME=toolcache-test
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
EOF

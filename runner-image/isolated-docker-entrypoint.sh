#!/usr/bin/env bash

# Copyright (c) 2026 Mechemsi. All rights reserved.
# Licensed under the MIT License. See LICENSE file in the project root.

# Isolated runner with Docker (pool job_docker): start a Docker daemon of this
# container's own, then the normal entrypoint. Runs under sysbox-runc, so root
# here is an unprivileged user on the host and the daemon's images, containers
# and build cache go away with the container. The host socket is never mounted.

set -euo pipefail

: "${RORCH_JIT_CONFIG:?GitHub JIT config is required}"
readonly socket=/var/run/docker.sock
if [[ -e "$socket" || -L "$socket" ]]; then
    echo "ERROR: An isolated runner must not see another Docker socket" >&2
    exit 1
fi

# Own address ranges, away from the host's runner bridge, so routes never clash.
mirror=""
if [[ -n "${RORCH_DOCKER_MIRROR:-}" ]]; then
    mirror=$(printf ', "registry-mirrors": ["%s"]' "$RORCH_DOCKER_MIRROR")
fi
mkdir -p /etc/docker
cat > /etc/docker/daemon.json <<EOF
{
  "bip": "10.211.0.1/24",
  "default-address-pools": [{"base": "10.212.0.0/16", "size": 24}],
  "log-driver": "json-file",
  "log-opts": {"max-size": "20m", "max-file": "2"}${mirror}
}
EOF
unset RORCH_DOCKER_MIRROR

export DOCKER_HOST="unix://$socket"
dockerd --host "$DOCKER_HOST" >/var/log/dockerd.log 2>&1 &
readonly daemon_pid=$!

while ! timeout 2 docker info >/dev/null 2>&1; do
    if ! kill -0 "$daemon_pid" 2>/dev/null || (( SECONDS >= 60 )); then
        echo "ERROR: The isolated runner's own Docker daemon did not start" >&2
        tail -n 30 /var/log/dockerd.log >&2 || true
        exit 1
    fi
    sleep 1
done
echo "==> Own Docker daemon up: $(docker version --format '{{.Server.Version}}') ($(docker info --format '{{.Driver}}'))"

exec /entrypoint.sh

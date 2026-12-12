#!/bin/bash

# Copyright (c) 2026 Mechemsi. All rights reserved.
# Licensed under the MIT License. See LICENSE file in the project root.

set -e

# ── Root phase: join the Docker socket's group, then drop to `runner` ────────
# The image is published once and run on many hosts, each with its own docker
# group GID. Read it from the mounted socket, give `runner` a group with that
# GID, and re-exec this script as `runner` with the new group list. Every
# runner container is fresh (ephemeral), so this edits only its own /etc/group.
DOCKER_SOCK="${DOCKER_SOCK:-/var/run/docker.sock}"
if [[ "$(id -u)" == "0" ]]; then
    if [[ -S "$DOCKER_SOCK" ]]; then
        sock_gid=$(stat -c %g "$DOCKER_SOCK")
        sock_group=$(getent group "$sock_gid" | cut -d: -f1)
        if [[ -z "$sock_group" ]]; then
            sock_group=docker-host
            groupadd -g "$sock_gid" "$sock_group"
        fi
        if ! id -nG runner | tr ' ' '\n' | grep -qx "$sock_group"; then
            usermod -aG "$sock_group" runner
        fi
        echo "==> Docker socket GID ${sock_gid}: runner joined group ${sock_group}"
    else
        echo "WARN: ${DOCKER_SOCK} is not a socket; starting without Docker access"
    fi
    exec setpriv --reuid=runner --regid=runner --init-groups \
        env HOME=/home/runner USER=runner LOGNAME=runner "$0" "$@"
fi

# ── Validation ────────────────────────────────────────────────────────────────
if [[ -n "${RORCH_MAIN_JIT_CONFIG:-}" ]]; then
    required_vars=("RORCH_MAIN_JIT_CONFIG" "RUNNER_NAME")
elif [[ -n "${RORCH_JIT_CONFIG:-}" ]]; then
    required_vars=("RORCH_JIT_CONFIG" "RUNNER_NAME")
elif [[ "${RORCH_PROVIDER:-github}" == "gitea" ]]; then
    required_vars=("GITEA_RUNNER_REGISTRATION_TOKEN" "GITEA_URL" "GITHUB_OWNER" "GITHUB_REPO" "RUNNER_NAME")
else
    required_vars=("GITHUB_PAT" "GITHUB_OWNER" "GITHUB_REPO" "RUNNER_NAME")
fi
for var in "${required_vars[@]}"; do
    if [[ -z "${!var}" ]]; then
        echo "ERROR: $var is required"
        exit 1
    fi
done

# ── Fix ownership of mounted cache dirs ──────────────────────────────────────
# Docker creates bind-mount host dirs as root; the runner user needs write access.
for d in ~/.cache ~/.npm ~/.composer ~/.nuget; do
    if [ -d "$d" ] && [ ! -w "$d" ]; then
        sudo chown -R runner:runner "$d"
    fi
done

# ── Warm toolcache from staged binaries ──────────────────────────────────────
# Include the manifest path in the key so both the Node version and npm revision
# select the cache. A hidden directory keeps it out of legacy toolcache globs.
readonly STAGING="/opt/toolcache-staging"
node_revision=$(cd "$STAGING" && sha256sum node/*/x64/.rorch-revision)
# The layout version keeps runners that write the shared cache directly (before
# toolcache.sh) in their own namespace during a rolling upgrade: they delete and
# recopy versions in place, which only the private caches tolerate.
readonly TOOLCACHE_LAYOUT=2
cache_key=$(printf 'layout %s\n%s\n' "$TOOLCACHE_LAYOUT" "$node_revision" | sha256sum)
readonly TOOLCACHE="/opt/hostedtoolcache/.rorch-${cache_key%% *}"
export RUNNER_TOOL_CACHE="$TOOLCACHE" AGENT_TOOLSDIRECTORY="$TOOLCACHE"

# Resolve one directory at a time and keep it as the working directory so
# replacing a parent path after the check cannot redirect the cleanup.
enter_cache_directory() {
    local expected="$PWD/$1"
    if [[ -L "./$1" ]] || ! sudo mkdir -p -- "./$1" ||
        ! cd -P -- "./$1" || [[ "$(/bin/pwd -P)" != "$expected" ]]; then
        echo "ERROR: Unsafe toolcache directory: $expected" >&2
        return 1
    fi
}

warm_cache_version() (
    local tool="$1" version_dir="$2" version revision
    version=$(basename "$version_dir")
    revision="${version_dir}x64/.rorch-revision"
    enter_cache_directory "$version"
    if [[ ! -L x64 && ! -L x64.complete && -f x64.complete ]] &&
        { [[ ! -f "$revision" ]] || cmp -s "$revision" x64/.rorch-revision; }; then
        return 0
    fi
    echo "==> Warming toolcache: $tool $version"
    sudo rm -f -- x64.complete
    sudo rm -rf -- x64
    sudo cp -aT -- "${version_dir}x64" x64
    sudo chown -hR runner:runner -- .
    touch x64.complete
)

# Serialize startups for this revision and publish completion after the copy.
(
    cd -P -e -- /opt
    enter_cache_directory hostedtoolcache
    enter_cache_directory "${TOOLCACHE##*/}"
    exec 9<.
    flock -x 9
    for tool_dir in "$STAGING"/*/; do
        (
            tool=$(basename "$tool_dir")
            enter_cache_directory "$tool"
            for version_dir in "$tool_dir"/*/; do
                warm_cache_version "$tool" "$version_dir"
            done
        )
    done

    # Setup actions need to be able to add tools and versions.
    sudo chown runner:runner -- .
    for tool_dir in ./*; do
        if [[ ! -L "$tool_dir" && -d "$tool_dir" && ! -O "$tool_dir" ]]; then
            sudo chown -h runner:runner -- "$tool_dir"
        fi
    done
)

# ── Private toolcache over the shared one (toolcache.sh) ─────────────────────
# Setup actions delete and recopy a version they install; in the shared cache
# that broke parallel jobs installing the same new release. This runner's own
# cache, under /opt/hostedtoolcache so container jobs can mount it, holds hard
# links of every complete shared version. Its lock (fd 8, inherited by the
# agent) marks it in use; a free lock lets the next runner's sweep remove it.
readonly PRIVATE_ROOT="/opt/hostedtoolcache/.rorch-private"
sudo mkdir -p -- "$PRIVATE_ROOT"
sudo chown runner:runner -- "$PRIVATE_ROOT"
export RORCH_SHARED_TOOLCACHE="$TOOLCACHE"
export RORCH_PRIVATE_TOOLCACHE
RORCH_PRIVATE_TOOLCACHE=$(mktemp -d -- "$PRIVATE_ROOT/${RUNNER_NAME//[^A-Za-z0-9_.-]/_}.XXXXXX")
# 0755: container jobs may run as another non-root UID and must reach the tools
chmod 0755 -- "$RORCH_PRIVATE_TOOLCACHE"
# Locked under a hidden name, then renamed: the sweep only ever sees held locks.
exec 8>"$PRIVATE_ROOT/.${RORCH_PRIVATE_TOOLCACHE##*/}.lock.new"
flock -x 8
mv -T -- "$PRIVATE_ROOT/.${RORCH_PRIVATE_TOOLCACHE##*/}.lock.new" "$RORCH_PRIVATE_TOOLCACHE.lock"
/usr/local/bin/rorch-toolcache.sh sweep "$PRIVATE_ROOT" ||
    echo "WARN: stale private toolcaches not swept; the next runner tries again"
/usr/local/bin/rorch-toolcache.sh link "$RORCH_SHARED_TOOLCACHE" "$RORCH_PRIVATE_TOOLCACHE"
export RUNNER_TOOL_CACHE="$RORCH_PRIVATE_TOOLCACHE" AGENT_TOOLSDIRECTORY="$RORCH_PRIVATE_TOOLCACHE"
# Publishing only pays where the shared cache outlives the runner (the host
# bind mount); isolated and main-trusted runners keep their installs private.
if mountpoint -q /opt/hostedtoolcache && [[ "${RORCH_TOOLCACHE_EPHEMERAL:-}" != "1" ]]; then
    export ACTIONS_RUNNER_HOOK_JOB_COMPLETED=/usr/local/bin/rorch-toolcache.sh
fi

RUNNER_LABELS="${RUNNER_LABELS:-self-hosted,linux,x64,docker}"
RUNNER_GROUP="${RUNNER_GROUP:-Default}"
GITHUB_BASE="https://github.com/${GITHUB_OWNER}/${GITHUB_REPO}"
API_BASE="https://api.github.com/repos/${GITHUB_OWNER}/${GITHUB_REPO}"

echo "==> Starting ${RORCH_PROVIDER:-github} runner: ${RUNNER_NAME}"
echo "    Repo:   ${GITEA_URL:-https://github.com}/${GITHUB_OWNER}/${GITHUB_REPO}"
echo "    Labels: ${RUNNER_LABELS}"

# ── Verify Docker socket is accessible ───────────────────────────────────────
if [[ "${RORCH_NO_DOCKER:-}" == "1" ]]; then
    echo "==> No Docker for this runner (isolated pool)"
else
    echo "==> Checking Docker socket..."
    if ! docker info > /dev/null 2>&1; then
        echo "ERROR: Cannot connect to Docker socket at /var/run/docker.sock"
        echo "       Make sure the container is started with -v /var/run/docker.sock:/var/run/docker.sock"
        exit 1
    fi
    echo "    Docker OK: $(docker version --format '{{.Server.Version}}' 2>/dev/null)"
fi

if [[ -n "${RORCH_MAIN_JIT_CONFIG:-}" ]]; then
    jit_config="$RORCH_MAIN_JIT_CONFIG"
    unset RORCH_MAIN_JIT_CONFIG
    exec ./run.sh --jitconfig "$jit_config"
fi
# Isolated pool: a one-job registration made by the orchestrator, no PAT in here.
if [[ -n "${RORCH_JIT_CONFIG:-}" ]]; then
    jit_config="$RORCH_JIT_CONFIG"
    unset RORCH_JIT_CONFIG
    exec ./run.sh --jitconfig "$jit_config"
fi

# ── Gitea: gitea-runner instead of the GitHub agent ──────────────────────────
if [[ "${RORCH_PROVIDER:-github}" == "gitea" ]]; then
    # The orchestrator fetched this token, so the account token never enters this container.
    # A job with the Docker socket can still read it through `docker inspect`; it only registers runners.
    export GITEA_RUNNER_REGISTRATION_TOKEN
    # :host = jobs run directly in this container, with its tools and caches, as on GitHub.
    GITEA_LABELS=$(echo "$RUNNER_LABELS" | tr -d ' ' | sed -E 's/([^,]+)/\1:host/g')
    cat > gitea-runner.yaml <<EOF
log:
  level: info
runner:
  file: .runner
  capacity: 1
cache:
  enabled: false
host:
  workdir_parent: ${PWD}/_work
EOF
    gitea-runner register --no-interactive --config gitea-runner.yaml \
        --instance "${GITEA_URL%/}" --name "${RUNNER_NAME}" --labels "$GITEA_LABELS" --ephemeral
    unset GITEA_RUNNER_REGISTRATION_TOKEN
    echo "==> Runner registered, waiting for job..."
    exec gitea-runner daemon --config gitea-runner.yaml
fi

# ── Get registration token from GitHub ───────────────────────────────────────
echo "==> Fetching registration token..."
REG_TOKEN=$(curl -s -X POST \
    -H "Authorization: Bearer ${GITHUB_PAT}" \
    -H "Accept: application/vnd.github+json" \
    "${API_BASE}/actions/runners/registration-token" \
    | jq -r .token)

if [[ -z "$REG_TOKEN" || "$REG_TOKEN" == "null" ]]; then
    echo "ERROR: Failed to get registration token. Check GITHUB_PAT and repo access."
    exit 1
fi

# ── Register runner ───────────────────────────────────────────────────────────
echo "==> Registering runner..."
./config.sh \
    --url "${GITHUB_BASE}" \
    --token "${REG_TOKEN}" \
    --name "${RUNNER_NAME}" \
    --labels "${RUNNER_LABELS}" \
    --runnergroup "${RUNNER_GROUP}" \
    --unattended \
    --ephemeral

# ── Cleanup on exit ───────────────────────────────────────────────────────────
cleanup() {
    echo "==> Runner exiting, cleaning up..."
    ./config.sh remove --token "${REG_TOKEN}" 2>/dev/null || true
}
trap cleanup EXIT INT TERM

# ── Run ───────────────────────────────────────────────────────────────────────
echo "==> Runner registered, waiting for job..."
./run.sh

echo "==> Job completed (ephemeral runner exiting)"

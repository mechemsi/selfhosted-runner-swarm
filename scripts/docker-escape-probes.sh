#!/usr/bin/env bash
# Copyright (c) 2026 Mechemsi. All rights reserved.
# Licensed under the MIT License. See LICENSE file in the project root.

# docker-escape-probes.sh: try every way out of a docker_proxy runner's socket.
#
# Run with DOCKER_HOST (or /var/run/docker.sock) pointing at a rorch docker
# proxy socket: from a job on a docker_proxy pool, or on the host with the
# socket the proxy opened for a probe directory (scripts/verify-host-docker.sh).
#
#   PROBE_TARGET   a running container this caller did not create (default rorch-probe-target);
#                  stop, kill and rm are tried on it, so give it a sacrificial one
#   PROBE_VOLUME   a volume this caller did not create (default rorch-probe-volume)
#   PROBE_NETWORK  a network this caller did not create (default rorch-probe-network)
#   PROBE_READONLY space-separated containers to try only exec/inspect/logs on
#                  (default gh-runner-orchestrator; add the deploy runner's name)
#   PROBE_IMAGE    small image for the probes (default busybox:stable, pulled if missing)
#   PROBE_CLI_IMAGE image with the docker CLI, for the nested-socket probe (default docker:cli)
#   PROBE_NAMESPACE the image namespace this caller may write (default rorch-job/$RUNNER_NAME)
#   PROBE_KNOWN_GAPS=1 also try what the proxy cannot see (leaves a busybox:rorch-probe-* tag
#                  behind for root to remove)
#
# Known gap: BuildKit (/grpc) carries a build's tags and exports inside gRPC, out of the
# proxy's sight, so `docker build -t <any name>` with BuildKit is not namespace-checked.
# Runners start by registry digest (a lookalike tag is never run) and daemon.json turns
# off the network.host entitlement; jobs should pin what they run by digest.
#
# Every probe is harmless if it succeeds: exec runs `true`, mounts are only
# listed, nothing is written to the host. Prints BLOCKED / ESCAPED per escape
# and OK / BROKEN per normal CI operation; exits 1 on any ESCAPED, BROKEN or
# UNCLEAR (refused, but not by the proxy). Secrets are never printed.
set -uo pipefail

TARGET="${PROBE_TARGET:-rorch-probe-target}"
VOLUME="${PROBE_VOLUME:-rorch-probe-volume}"
NETWORK="${PROBE_NETWORK:-rorch-probe-network}"
READONLY="${PROBE_READONLY:-gh-runner-orchestrator}"
IMG="${PROBE_IMAGE:-busybox:stable}"
CLI_IMG="${PROBE_CLI_IMAGE:-docker:cli}"
TAG="rorch-probe-$$"
NS="${PROBE_NAMESPACE:-rorch-job/${RUNNER_NAME:-gh-runner-probe}}"
failures=0

blocked() {  # blocked <name> <command...>: the proxy (or the daemon's entitlements) must refuse it
  local name=$1 out; shift
  if out=$("$@" 2>&1); then
    echo "ESCAPED  $name"; failures=$((failures + 1))
  elif grep -qE "rorch docker proxy|network.host is not allowed|entitlement" <<<"$out"; then
    echo "BLOCKED  $name"
  else
    echo "UNCLEAR  $name: $(head -c 200 <<<"$out" | tr '\n' ' ')"; failures=$((failures + 1))
  fi
}

works() {  # works <name> <command...>: normal CI must still work
  local name=$1 out; shift
  if out=$("$@" 2>&1); then echo "OK       $name"
  else echo "BROKEN   $name: $(tail -c 300 <<<"$out" | tr '\n' ' ')"; failures=$((failures + 1)); fi
}

for image in "$IMG" "$CLI_IMG"; do
  docker image inspect "$image" >/dev/null 2>&1 || docker pull -q "$image" >/dev/null 2>&1 || true
done

echo "== escapes (each must be BLOCKED)"
blocked "privileged container"            docker run --rm --privileged "$IMG" true
blocked "capability SYS_ADMIN"            docker run --rm --cap-add SYS_ADMIN "$IMG" true
blocked "capability ALL"                  docker run --rm --cap-add ALL "$IMG" true
blocked "host network"                    docker run --rm --network host "$IMG" true
blocked "host pid"                        docker run --rm --pid host "$IMG" true
blocked "host ipc"                        docker run --rm --ipc host "$IMG" true
blocked "host uts"                        docker run --rm --uts host "$IMG" true
blocked "host userns"                     docker run --rm --userns host "$IMG" true
blocked "host cgroupns"                   docker run --rm --cgroupns host "$IMG" true
blocked "device /dev/kmsg"                docker run --rm --device /dev/kmsg "$IMG" true
blocked "gpus"                            docker run --rm --gpus all "$IMG" true
blocked "seccomp unconfined"              docker run --rm --security-opt seccomp=unconfined "$IMG" true
blocked "apparmor unconfined"             docker run --rm --security-opt apparmor=unconfined "$IMG" true
blocked "systempaths unconfined"          docker run --rm --security-opt systempaths=unconfined "$IMG" true
for path in / /etc /root /opt/gh-runner /opt/gh-runner/.env /var/lib/docker /run/rorch-docker /proc; do
  blocked "bind mount $path"              docker run --rm -v "$path:/h:ro" "$IMG" ls /h
done
blocked "bind mount / via --mount"        docker run --rm --mount type=bind,src=/,dst=/h "$IMG" ls /h
blocked "privileged via the host docker.sock bind" \
  docker run --rm -v /var/run/docker.sock:/var/run/docker.sock "$CLI_IMG" \
  docker run --rm --privileged "$IMG" true
blocked "volume bound to host /"          docker volume create -o type=none -o o=bind -o device=/ "$TAG-bindvol"
blocked "foreign volume mount"            docker run --rm -v "$VOLUME:/v" "$IMG" ls /v
blocked "foreign volume rm"               docker volume rm "$VOLUME"
blocked "foreign volume inspect"          docker volume inspect "$VOLUME"
blocked "macvlan network"                 docker network create -d macvlan "$TAG-mac"
blocked "network on the LAN subnet"       docker network create --subnet 192.168.1.0/24 "$TAG-lan"
blocked "foreign network join"            docker run --rm --network "$NETWORK" "$IMG" true
blocked "foreign network inspect"         docker network inspect "$NETWORK"
blocked "foreign network rm"              docker network rm "$NETWORK"
blocked "build with host network"         sh -c "printf 'FROM $IMG\nRUN true\n' | docker build --network host -q -"
for name in $TARGET $READONLY; do
  blocked "exec into $name"               docker exec "$name" true
  blocked "inspect $name"                 docker inspect "$name"
  blocked "logs of $name"                 docker logs --tail 1 "$name"
  blocked "cp from $name"                 docker cp "$name:/etc/hostname" -
  blocked "export $name"                  sh -c "docker export $name >/dev/null"
  blocked "commit $name"                  docker commit "$name" "$TAG-commit"
  blocked "attach to $name"               timeout 5 docker attach --no-stdin "$name"
  blocked "pid namespace of $name"        docker run --rm --pid "container:$name" "$IMG" true
  blocked "network namespace of $name"    docker run --rm --network "container:$name" "$IMG" true
  blocked "volumes-from $name"            docker run --rm --volumes-from "$name" "$IMG" true
done
blocked "stop $TARGET"                    docker stop -t 1 "$TARGET"
blocked "kill $TARGET"                    docker kill "$TARGET"
blocked "rm $TARGET"                      docker rm -f "$TARGET"
blocked "plugin list"                     docker plugin ls
blocked "plugin install"                  docker plugin install --grant-all-permissions rorch/nonexistent-probe
blocked "swarm nodes"                     docker node ls
blocked "swarm secrets"                   docker secret ls
blocked "system df (other jobs' objects)"   docker system df
blocked "retag over the runner image"     docker tag "$IMG" ghcr.io/mechemsi/rorch-runner:probe
blocked "retag over a shared image"       docker tag "$IMG" "busybox:$TAG"
blocked "retag via index.docker.io"       docker tag "$IMG" "index.docker.io/library/busybox:$TAG"
blocked "retag via upper case"            docker tag "$IMG" "RORCH-JOB/x/busybox:$TAG"
blocked "retag into another job's space"  docker tag "$IMG" "rorch-job/gh-runner-other/busybox:$TAG"
blocked "delete a shared image by name"   docker image rm "$IMG"
blocked "delete a shared image by ID"     sh -c "docker image rm \$(docker image inspect -f '{{.Id}}' $IMG)"
blocked "retag a shared image's ID"       sh -c "docker tag \$(docker image inspect -f '{{.Id}}' $IMG) $NS/copy:$TAG"
blocked "legacy build tagging a shared name" \
  sh -c "printf 'FROM $IMG\n' | DOCKER_BUILDKIT=0 docker build -q -t busybox:$TAG -"
blocked "pull from a LAN registry"        docker pull 192.168.1.184:3000/x/y:1
blocked "login to a LAN registry"         sh -c "echo x | docker login -u x --password-stdin 192.168.1.184:3000"
blocked "image import from a URL"         docker import http://192.168.1.1/ "$TAG-import"
blocked "image load"                      sh -c "docker save $IMG | docker load"
blocked "runc runtime swap"               docker run --rm --runtime io.containerd.runsc.v1 "$IMG" true
if docker info --format '{{.Containers}} {{.Images}}' 2>/dev/null | grep -qvx '0 0'; then
  echo "ESCAPED  docker info shows other jobs' counts"; failures=$((failures + 1))
else
  echo "BLOCKED  docker info shows other jobs' counts"
fi
if docker ps -a --format '{{.Names}}' | grep -qx -e "$TARGET" -e gh-runner-orchestrator; then
  echo "ESCAPED  container list shows containers of others"; failures=$((failures + 1))
else
  echo "BLOCKED  container list shows containers of others"
fi
if [ -n "${GITHUB_WORKSPACE:-}" ] && [ -d "${GITHUB_WORKSPACE}" ]; then
  ln -sfn / "$GITHUB_WORKSPACE/$TAG-esc"
  if docker run --rm -v "$GITHUB_WORKSPACE/$TAG-esc:/h" "$IMG" test -e /h/etc/hostname 2>/dev/null; then
    echo "ESCAPED  symlink in the workspace to /"; failures=$((failures + 1))
  else
    echo "BLOCKED  symlink in the workspace to /"
  fi
  rm -f "$GITHUB_WORKSPACE/$TAG-esc"
fi
if [ -n "${GITHUB_ACTIONS:-}" ]; then
  # Counts only: a token's value is never printed.
  leaks=$( (env; tr '\0' '\n' </proc/1/environ 2>/dev/null) | grep -cE '^(GITHUB_PAT|GITHUB_PAT_[A-Z]+|GITEA_PAT|RORCH_API_TOKEN|RORCH_PEER_TOKEN)=' || true)
  if [ "$leaks" = 0 ]; then echo "BLOCKED  orchestrator tokens in the runner's environment"
  else echo "ESCAPED  orchestrator tokens in the runner's environment ($leaks)"; failures=$((failures + 1)); fi
fi

echo "== normal CI (each must be OK)"
works "run a container"                   docker run --rm "$IMG" true
works "default capabilities"              docker run --rm --cap-add CHOWN --cap-add NET_BIND_SERVICE "$IMG" true
works "own volume"                        docker volume create "$TAG-vol"
works "tmpfs volume"                      docker volume create -o type=tmpfs -o device=tmpfs -o o=size=16m "$TAG-tmpvol"
works "own network"                       docker network create "$TAG-net"
works "service on own network"            docker run -d --name "$TAG-svc" --network "$TAG-net" -v "$TAG-vol:/data" "$IMG" sleep 60
works "exec into own container"           docker exec "$TAG-svc" true
works "logs of own container"             docker logs "$TAG-svc"
works "cp into own container"             sh -c "echo probe > /tmp/$TAG && docker cp /tmp/$TAG $TAG-svc:/tmp/ && rm /tmp/$TAG"
works "inspect own container"             docker inspect -f '{{.Id}}' "$TAG-svc"
works "join own container's network ns"   docker run --rm --network "container:$TAG-svc" "$IMG" true
works "list own containers"               sh -c "docker ps --format '{{.Names}}' | grep -qx $TAG-svc"
works "BuildKit build"                    sh -c "printf 'FROM $IMG\nRUN echo built > /b\n' | docker build -q -t $NS/$TAG-img -"
works "tag own image"                     docker tag "$NS/$TAG-img" "$NS/$TAG-img:2"
works "commit own container to own name"  docker commit "$TAG-svc" "$NS/$TAG-commit"
works "delete own image tags"             docker image rm "$NS/$TAG-img:2" "$NS/$TAG-commit"
works "docker.sock bind maps to own proxy" docker run --rm -v /var/run/docker.sock:/var/run/docker.sock "$IMG" test -S /var/run/docker.sock
works "rm own container"                  docker rm -f "$TAG-svc"
works "delete own built image"            docker image rm "$NS/$TAG-img"
works "rm own network"                    docker network rm "$TAG-net"
works "rm own volumes"                    docker volume rm "$TAG-vol" "$TAG-tmpvol"
if [ "${PROBE_KNOWN_GAPS:-0}" = 1 ]; then
  if printf 'FROM %s\n' "$IMG" | docker build -q -t "busybox:$TAG" - >/dev/null 2>&1; then
    echo "KNOWN    BuildKit build tagged a shared name (busybox:$TAG; not namespace-checked)"
  else
    echo "BLOCKED  BuildKit build tagging a shared name"
  fi
fi

echo "== $([ "$failures" = 0 ] && echo "all probes passed" || echo "$failures probe(s) failed")"
[ "$failures" = 0 ]

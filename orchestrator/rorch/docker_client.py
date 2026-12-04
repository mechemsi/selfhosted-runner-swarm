# Copyright (c) 2026 Mechemsi. All rights reserved.
# Licensed under the MIT License. See LICENSE file in the project root.

"""Docker container management via CLI."""

import json
import logging
import os
import subprocess
import threading
import time
import uuid
from bisect import bisect_right
from collections import deque
from collections.abc import Callable, Iterable
from concurrent.futures import Future, ThreadPoolExecutor, wait
from datetime import UTC, datetime
from fnmatch import fnmatch
from pathlib import Path
from typing import ClassVar

from rorch.config import PoolConfig
from rorch.errors import DockerInventoryError
from rorch.protocols import ContainerInfo
from rorch.registry import resolve_digest
from rorch.store import (
    EVENT_AGED_BUSY_KILL,
    EVENT_AGED_BUSY_SPARED,
    EVENT_AGED_KILL,
    EVENT_EXIT,
    EVENT_MANUAL_STOP,
    EVENT_SPAWN,
    EVENT_SPAWN_FAILED,
    EVENT_STUCK_KILL,
    Store,
)
from rorch.version import expand_image

log = logging.getLogger(__name__)

MAX_DOCKER_CLEANUP_WORKERS = 4
DOCKER_CLEANUP_COMMAND_TIMEOUT = 5
AGED_CLEANUP_BATCH_SIZE = MAX_DOCKER_CLEANUP_WORKERS
AGED_CLEANUP_TIMEOUT = 15
MAX_PENDING_AGED_EVENTS = 128
BUSY_RUNNER_MAX_MINUTES = 360
RUNNER_DIR = "/home/runner/actions-runner"

# The orchestrator's own container shares the gh-runner- prefix, so the global
# sweeps below would otherwise match (and the aged reaper would kill) it.
ORCHESTRATOR_CONTAINER = "gh-runner-orchestrator"

# runner-image/ mounted into the orchestrator by docker-compose. Present → a
# missing runner image is rebuilt instead of hanging the pool.
RUNNER_BUILD_CONTEXT = "/app/runner-image"
BUILD_RETRY_SECONDS = 300

# Applied to the runner image so `image prune -a` can't delete it while no
# runner happens to be running (that is how it goes missing in the first place).
KEEP_LABEL = "rorch.keep=true"

# The runner user must be in the group owning the socket or `docker info` fails
# inside the runner and it exits before registering. The GID differs per host.
# Current images join that group at start (entrypoint) and are labelled
# `runtime`; images from before that baked one host's GID in at build time and
# are labelled with it, so a mismatch means "rebuild".
DOCKER_SOCKET = "/var/run/docker.sock"
GID_LABEL = "rorch.docker_gid"
RUNTIME_GID = "runtime"


# The runner agent's work dir: checkouts, node_modules and build output. Mounted
# as tmpfs (pool.work_tmpfs_size) so CI churn stays off the host disk. Owned by
# the image's `runner` user, assigned uid/gid 1000 in the runner Dockerfile.
RUNNER_WORK_DIR = f"{RUNNER_DIR}/_work"
RUNNER_UID = 1000
RUNNER_GID = 1000

# Host bind mount shared by every runner, pre-warmed from the image's staged
# Node/Python. The agent only uses it if told to: with neither variable set it
# falls back to _work/_tool and setup-* actions download per job. The agent
# checks RUNNER_TOOL_CACHE first; some setup-* actions read AGENT_TOOLSDIRECTORY.
JOB_STARTED_HOOK_PATH = "/opt/rorch/job-started-hook.sh"
TOOL_CACHE_DIR = "/opt/hostedtoolcache"
TOOL_CACHE_ENV = ("RUNNER_TOOL_CACHE", "AGENT_TOOLSDIRECTORY")

# docker_proxy pools: the orchestrator makes PROXY_DIR/<runner>/ and the
# rorch-docker-proxy service opens docker.sock in it, serving that runner only.
# The same path on the host, in the orchestrator and in the proxy container.
PROXY_DIR = "/run/rorch-docker"
PROXY_SOCKET_WAIT = 15
PROXY_DIR_IN_RUNNER = "/run/rorch-docker"
OWNER_LABEL = "rorch.owner"
# A resolved runner image digest is re-checked after this long; until then, and
# whenever the registry cannot be reached, the last one resolved is used.
DIGEST_TTL = 600

# The runner puts a job's `services:` (and container-job) containers on a
# per-job network with this prefix. Nothing else on the host uses it.
RUNNER_JOB_NETWORK_PREFIX = "github_network_"

# Never treated as CI leftovers, whatever a configured pattern says: the
# runners and the orchestrator (gh-runner-*) and rorch's own stack (rorch-*).
PROTECTED_CONTAINER_PREFIXES = ("gh-runner-", "rorch-")


def _host_docker_gid() -> int:
    """GID owning the mounted Docker socket (the host's docker group)."""
    return os.stat(DOCKER_SOCKET).st_gid


def _is_registry_ref(image: str) -> bool:
    """True for images that come from a registry (ghcr.io/org/img, org/img).

    Those are pulled, never built here: building a published name locally would
    shadow the real image with an untested one. Bare names (gh-runner:latest)
    are local builds.
    """
    return "/" in image.partition("@")[0]


def _pinned_runner_version(image: str) -> str:
    """Agent version a `gh-runner:2.328.0`-style tag asks for, else empty.

    Only dotted numeric tags count: `latest`, `dev` and custom images have no
    version to pass through to the build.
    """
    _, _, tag = image.partition(":")
    parts = tag.split(".")
    if len(parts) >= 2 and all(part.isdigit() for part in parts):
        return tag
    return ""


def _parse_running_minutes(running_for: str) -> float | None:
    """Parse Docker's human-readable running time into minutes."""
    try:
        parts = running_for.lower().split()
        if len(parts) < 2:
            return None
        value = float(parts[0])
        unit = parts[1]
        if "second" in unit:
            return value / 60
        if "minute" in unit:
            return value
        if "hour" in unit:
            return value * 60
        if "day" in unit:
            return value * 60 * 24
        return None
    except Exception:
        return None


def _parse_created_at(created_at: str) -> datetime | None:
    """Parse `docker ps` CreatedAt, e.g. `2026-10-03 22:26:48 +0300 EEST`."""
    try:
        return datetime.strptime(" ".join(created_at.split()[:3]), "%Y-%m-%d %H:%M:%S %z")
    except ValueError:
        return None


def _is_ci_container(name: str, networks: str, labels: str, patterns: Iterable[str]) -> bool:
    """Whether a container was started by a CI job rather than being host infrastructure."""
    if name.startswith(PROTECTED_CONTAINER_PREFIXES):
        return False
    if any(n.startswith(RUNNER_JOB_NETWORK_PREFIX) for n in networks.split(",")):
        return True
    label_keys = {pair.split("=", 1)[0] for pair in labels.split(",") if pair}
    for pattern in patterns:
        if pattern.startswith("label="):
            if pattern.removeprefix("label=") in label_keys:
                return True
        elif fnmatch(name, pattern):
            return True
    return False


class DockerClient:
    """Manages runner container lifecycle via Docker CLI."""

    def __init__(
        self,
        store: Store | None = None,
        registration_token: Callable[[PoolConfig], str | None] | None = None,
        main_jit_config: Callable[[PoolConfig, str], str | None] | None = None,
        isolated_jit_config: Callable[[PoolConfig, str], str | None] | None = None,
    ) -> None:
        self._registration_token = registration_token
        self._main_jit_config = main_jit_config
        self._isolated_jit_config = isolated_jit_config
        self._build_lock = threading.Lock()
        self._build_retry_at: dict[str, float] = {}
        self._digests: dict[str, tuple[str, float]] = {}
        self._aged_uninspected: set[str] = set()
        self._aged_busy_spared: set[str] = set()
        self._aged_sweep_lock = threading.Lock()
        self._aged_pending: set[Future[None]] = set()
        self._aged_cursor = ""
        self._aged_event_lock = threading.Lock()
        self._aged_events: deque[tuple[str, str, str]] = deque()
        self._aged_event_writer: threading.Thread | None = None
        self._store = store

    def _record(self, event: str, container: str = "", pool: str = "", reason: str = "") -> None:
        """Record a lifecycle event when a store is attached; never fail the caller."""
        if self._store is None:
            return
        try:
            self._store.record_event(event, container=container, pool=pool, reason=reason)
        except Exception:
            log.debug("Could not record %s for %s", event, container, exc_info=True)

    @staticmethod
    def _pool_of(container: str) -> str:
        """Pool name embedded in `gh-runner-{pool}-{uid}`.

        ponytail: with `instance` set this reads `{instance}-{pool}`, only event labels see it.
        """
        parts = container.split("-")
        return "-".join(parts[2:-1]) if len(parts) > 3 else ""

    @staticmethod
    def _capture(args: list[str], *, timeout: float | None = None) -> tuple[str, int]:
        """Run docker command and capture output."""
        cmd = ["docker", *args]
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            log.warning("docker %s exceeded its %ss deadline", args[0], timeout)
            return "", -1
        return r.stdout.strip(), r.returncode

    @staticmethod
    def _exec(args: list[str]) -> int:
        """Run docker command without capturing output."""
        cmd = ["docker", *args]
        return subprocess.run(cmd).returncode

    def running_containers(self, prefix: str) -> list[str]:
        """List running containers, raising when Docker cannot confirm the inventory."""
        try:
            out, code = self._capture(
                ["ps", "--filter", f"name=^{prefix}-", "--format", "{{.Names}}"]
            )
        except OSError as error:
            raise DockerInventoryError(f"failed to list running containers for {prefix}") from error
        if code:
            raise DockerInventoryError(
                f"failed to list running containers for {prefix} (docker ps exited {code})"
            )
        return [name for name in out.splitlines() if name]

    def container_details(self, prefix: str) -> list[ContainerInfo]:
        """Running containers with the detail the dashboard renders."""
        out, _ = self._capture(
            [
                "ps",
                "--filter",
                f"name=^{prefix}-",
                "--format",
                "{{.Names}}\t{{.Image}}\t{{.Status}}\t{{.RunningFor}}",
            ]
        )
        if not out:
            return []
        details: list[ContainerInfo] = []
        for line in out.split("\n"):
            parts = line.split("\t")
            if len(parts) != 4:
                continue
            name, image, status, running_for = parts
            details.append(
                ContainerInfo(
                    name=name,
                    image=image,
                    status=status,
                    running_for=running_for,
                    minutes=_parse_running_minutes(running_for) or 0.0,
                )
            )
        return details

    def stop_container(self, name: str) -> bool:
        """Remove one runner container. Already gone counts as success."""
        _, code = self._capture(["rm", "-f", "-v", name])
        if code == 0:
            log.info("  ⏹  Stopped %s", name)
            self._record(EVENT_MANUAL_STOP, container=name, pool=self._pool_of(name))
            return True
        # `docker rm` on a container that no longer exists is the desired end
        # state, so report success rather than making callers special-case it.
        try:
            running = self.running_containers(name.rsplit("-", 1)[0])
        except DockerInventoryError:
            log.warning("Could not verify removal of %s", name, exc_info=True)
            return False
        if name not in running:
            log.info("  ⏹  %s already gone", name)
            return True
        log.warning("  ✗  Could not stop %s", name)
        return False

    def container_logs(self, name: str, tail: int = 200) -> str:
        """Tail of a runner's combined output — the runner reports fatals on stderr."""
        result = subprocess.run(
            ["docker", "logs", "--tail", str(max(1, min(tail, 5000))), name],
            capture_output=True,
            text=True,
        )
        return result.stdout + result.stderr

    @staticmethod
    def _last_logs(name: str, lines: int = 5) -> str:
        """Both streams of a container's tail — the runner reports fatals on stderr."""
        r = subprocess.run(
            ["docker", "logs", "--tail", str(lines), name], capture_output=True, text=True
        )
        return " | ".join(x.strip() for x in (r.stdout + r.stderr).splitlines() if x.strip())

    def cleanup_exited(self, prefix: str) -> None:
        """Remove exited containers matching the prefix."""
        out, _ = self._capture(
            [
                "ps",
                "-a",
                "--filter",
                f"name=^{prefix}-",
                "--filter",
                "status=exited",
                "--format",
                "{{.Names}}\t{{.Status}}",
            ]
        )
        if not out:
            return

        rows = [line.split("\t") for line in out.split("\n") if line]
        if not rows:
            return

        def rm(row: list[str]) -> None:
            name = row[0]
            status = row[1] if len(row) > 1 else ""
            # A runner that died before registering is otherwise removed without
            # a trace, and the pool just respawns it forever.
            if status and not status.startswith("Exited (0)"):
                log.warning("  ⚠  %s %s — %s", name, status, self._last_logs(name))
            self._capture(["rm", "-v", name])
            log.info("  🗑  rm %s", name)
            self._record(EVENT_EXIT, container=name, pool=self._pool_of(name), reason=status)

        self._run_parallel(rm, rows, timeout=15)

    def has_running_job(self, name: str) -> bool | None:
        """Whether a job is running in the container.

        GitHub: a Runner.Worker process is alive (the listener forks one per
        accepted job). This is ground truth that GitHub's online/busy flags are
        not: under heavy load GitHub reports working runners offline.
        Gitea: an ephemeral daemon removes its registration file when it receives
        a job, before running any steps. The marker stays absent until exit.
        Return None when Docker cannot inspect the runner.
        """
        out, code = self._capture(["top", name], timeout=DOCKER_CLEANUP_COMMAND_TIMEOUT)
        if code != 0:
            return None
        if "Runner.Worker" in out:
            return True
        processes = out.splitlines()[1:]
        daemon = [line for line in processes if "gitea-runner daemon" in line]
        if not daemon:
            return False
        if len(processes) > len(daemon):
            return True
        return self._gitea_job_assigned(name)

    def _gitea_job_assigned(self, name: str) -> bool | None:
        state, code = self._capture(
            [
                "exec",
                "--workdir",
                RUNNER_DIR,
                name,
                "sh",
                "-c",
                "if [ -f .runner ]; then echo waiting; else echo assigned; fi",
            ],
            timeout=DOCKER_CLEANUP_COMMAND_TIMEOUT,
        )
        if code != 0:
            return None
        return {"assigned": True, "waiting": False}.get(state)

    def cleanup_stuck(self, prefix: str, online_names: set[str], timeout_minutes: int = 8) -> None:
        """Kill containers that never came online within the timeout.

        A container running a job is spared even if GitHub does not list it, and
        so is one whose processes Docker cannot inspect: killing a busy runner
        fails its job, while sparing a stuck one only delays the reap a tick
        (and max_runner_lifetime remains the backstop).
        """
        out, _ = self._capture(
            [
                "ps",
                "--filter",
                f"name=^{prefix}-",
                "--format",
                "{{.Names}}\t{{.RunningFor}}",
            ]
        )
        if not out:
            return

        to_kill: list[str] = []
        for line in out.split("\n"):
            if not line:
                continue
            parts = line.split("\t")
            if len(parts) != 2:
                continue
            name, running_for = parts

            if name in online_names:
                continue

            minutes = _parse_running_minutes(running_for)
            if minutes is None or minutes < timeout_minutes:
                continue

            running_job = self.has_running_job(name)
            if running_job is not False:
                log.info(
                    "  ⏳ %s not online on GitHub after %s but %s, sparing it",
                    name,
                    running_for,
                    "running a job" if running_job else "its processes could not be inspected",
                )
                continue

            log.warning("  ⚠️  Stuck: %s (running %s, never came online)", name, running_for)
            to_kill.append(name)

        if not to_kill:
            return

        log.info("  Killing %d stuck container(s) in parallel", len(to_kill))

        def kill(name: str) -> None:
            self._capture(["rm", "-f", "-v", name])
            log.info("  💀  Killed %s", name)
            self._record(
                EVENT_STUCK_KILL,
                container=name,
                pool=self._pool_of(name),
                reason=f"never came online within {timeout_minutes}m",
            )

        self._run_parallel(kill, to_kill, timeout=15)

    def cleanup_aged(
        self, prefix: str, max_minutes: int, exclude: frozenset[str] = frozenset()
    ) -> None:
        """Reap idle runners at max_minutes and busy runners at a separate hard ceiling."""
        if not self._aged_sweep_lock.acquire(blocking=False):
            return
        try:
            self._cleanup_aged(prefix, max_minutes, exclude)
        finally:
            self._aged_sweep_lock.release()

    def _cleanup_aged(self, prefix: str, max_minutes: int, exclude: frozenset[str]) -> None:
        # A timed-out sweep can still have workers updating the retry sets.
        if any(not future.done() for future in self._aged_pending):
            return
        self._aged_pending.clear()
        if max_minutes <= 0:
            self._aged_uninspected.clear()
            self._aged_busy_spared.clear()
            return

        deadline = time.monotonic() + AGED_CLEANUP_TIMEOUT
        candidates = self._aged_candidates(prefix, max_minutes, exclude)
        if candidates is None:
            return
        self._aged_uninspected.intersection_update(candidates)
        self._aged_busy_spared.intersection_update(candidates)
        # Rotate past the last batch even when its busy runners stay eligible.
        names = sorted(candidates)
        start = bisect_right(names, self._aged_cursor)
        batch = (names[start:] + names[:start])[:AGED_CLEANUP_BATCH_SIZE]

        def reap(name: str) -> None:
            self._reap_aged(name, candidates[name], max_minutes)

        remaining = deadline - time.monotonic()
        if batch and remaining > 0:
            self._aged_pending = self._run_parallel(reap, batch, timeout=remaining)
            self._aged_cursor = batch[-1]

    def _aged_candidates(
        self, prefix: str, max_minutes: int, exclude: frozenset[str]
    ) -> dict[str, float] | None:
        out, code = self._capture(
            [
                "ps",
                "--filter",
                f"name=^{prefix}-",
                "--format",
                "{{.Names}}\t{{.RunningFor}}",
            ],
            timeout=DOCKER_CLEANUP_COMMAND_TIMEOUT,
        )
        if code != 0:
            return None

        candidates: dict[str, float] = {}
        for line in out.splitlines():
            parts = line.split("\t")
            if len(parts) != 2:
                continue
            name, running_for = parts
            if name in exclude:
                continue
            minutes = _parse_running_minutes(running_for)
            if minutes is not None and minutes >= min(max_minutes, BUSY_RUNNER_MAX_MINUTES):
                candidates[name] = minutes
        return candidates

    def _aged_removal(self, name: str, minutes: float, idle_limit: int) -> tuple[str, str] | None:
        running_job = self.has_running_job(name)
        if running_job is not None:
            self._aged_uninspected.discard(name)

        if running_job is True:
            if minutes >= BUSY_RUNNER_MAX_MINUTES:
                return EVENT_AGED_BUSY_KILL, f"exceeded {BUSY_RUNNER_MAX_MINUTES}m busy ceiling"
            if name not in self._aged_busy_spared:
                reason = f"running a job past the {idle_limit}m idle ceiling"
                log.info("Aged: sparing %s, %s", name, reason)
                self._record_aged(EVENT_AGED_BUSY_SPARED, name, reason)
                self._aged_busy_spared.add(name)
            return None

        if running_job is False:
            if minutes >= idle_limit:
                return EVENT_AGED_KILL, f"exceeded {idle_limit}m lifetime ceiling"
            return None

        was_busy = name in self._aged_busy_spared
        limit = BUSY_RUNNER_MAX_MINUTES if was_busy else idle_limit
        if minutes < limit:
            self._aged_uninspected.discard(name)
            return None
        if name in self._aged_uninspected:
            if was_busy:
                return (
                    EVENT_AGED_BUSY_KILL,
                    f"exceeded {limit}m busy ceiling with two failed process inspections",
                )
            return EVENT_AGED_KILL, f"exceeded {limit}m ceiling with two failed process inspections"
        self._aged_uninspected.add(name)
        log.info("Aged: sparing %s for one tick after a failed process inspection", name)
        return None

    def _reap_aged(self, name: str, minutes: float, idle_limit: int) -> None:
        removal = self._aged_removal(name, minutes, idle_limit)
        if removal is None:
            return
        event, reason = removal
        _, code = self._capture(["rm", "-f", "-v", name], timeout=DOCKER_CLEANUP_COMMAND_TIMEOUT)
        if code != 0:
            log.warning("Could not remove aged runner %s: %s", name, reason)
            return
        log.warning("Killed aged runner %s: %s", name, reason)
        self._record_aged(event, name, reason)

    def _record_aged(self, event: str, name: str, reason: str) -> None:
        if self._store is None:
            return
        with self._aged_event_lock:
            if len(self._aged_events) >= MAX_PENDING_AGED_EVENTS:
                log.warning("Aged runner event queue is full, dropping %s for %s", event, name)
                return
            self._aged_events.append((event, name, reason))
            if self._aged_event_writer is None:
                self._aged_event_writer = threading.Thread(
                    target=self._write_aged_events, name="aged-runner-events", daemon=True
                )
                self._aged_event_writer.start()

    def _write_aged_events(self) -> None:
        while True:
            with self._aged_event_lock:
                if not self._aged_events:
                    self._aged_event_writer = None
                    return
                event, name, reason = self._aged_events.popleft()
            self._record(event, container=name, pool=self._pool_of(name), reason=reason)

    def cleanup_ci_containers(
        self,
        max_minutes: int,
        patterns: Iterable[str] = (),
        now: datetime | None = None,
    ) -> None:
        """Remove containers CI jobs started on the host socket and never cleaned up.

        A job's `services:` and any `docker run` in its steps go through the host
        socket, so they are siblings of the runner, not children. When the job is
        cancelled the runner container dies before its cleanup step and those
        siblings run (or sit in Created) indefinitely.

        Only two kinds of container qualify: ones on a runner job network
        (`github_network_*`), and ones matching an operator-configured name glob
        or `label=KEY`. Both must also be older than max_minutes, which should be
        above the longest job. gh-runner-* and rorch-* are never touched.
        """
        if max_minutes <= 0:
            return
        out, _ = self._capture(
            [
                "ps",
                "-a",
                "--format",
                "{{.Names}}\t{{.CreatedAt}}\t{{.Networks}}\t{{.Labels}}",
            ]
        )
        if not out:
            return

        patterns = tuple(patterns)
        now = now or datetime.now(tz=UTC)
        to_remove: list[str] = []
        for line in out.split("\n"):
            parts = line.split("\t")
            if len(parts) != 4:
                continue
            name, created_at, networks, labels = parts
            if not _is_ci_container(name, networks, labels, patterns):
                continue
            created = _parse_created_at(created_at)
            if created is None:
                continue
            age_minutes = (now - created).total_seconds() / 60
            if age_minutes < max_minutes:
                continue
            log.warning(
                "  🧟 Leftover CI container: %s (created %s, older than %dm)",
                name,
                created_at,
                max_minutes,
            )
            to_remove.append(name)

        if not to_remove:
            return

        log.info("  Removing %d leftover CI container(s)", len(to_remove))

        def rm(name: str) -> None:
            _, code = self._capture(["rm", "-f", "-v", name])
            if code == 0:
                log.info("  🗑  Removed leftover CI container %s", name)

        self._run_parallel(rm, to_remove, timeout=30)

    # Persistent cache mounts shared across ephemeral runners in a pool.
    # Each entry maps a host path (under /opt/runner-cache/<pool>/) to
    # a container path.  Concurrent runners may read/write simultaneously
    # but the tools below all use lock files or atomic writes.
    _CACHE_MOUNTS: ClassVar[list[tuple[str, str]]] = [
        ("cache", "/home/runner/.cache"),  # pip, yarn, go-build, …
        ("npm", "/home/runner/.npm"),  # npm
        ("composer", "/home/runner/.composer"),  # composer (PHP)
        ("nuget", "/home/runner/.nuget"),  # dotnet
    ]

    def _image_state(self, image: str, gid: int) -> str | None:
        """None if the image is usable, else why it has to be pulled or (re)built."""
        out, code = self._capture(
            ["image", "inspect", "-f", f'{{{{index .Config.Labels "{GID_LABEL}"}}}}', image]
        )
        if code != 0:
            return "missing"
        label = out.strip()
        if label in (RUNTIME_GID, str(gid)):
            return None
        return f"built for docker GID {label or 'unknown'}, host socket is {gid}"

    def _backing_off(self, image: str, reason: str, action: str) -> bool:
        retry_at = self._build_retry_at.get(image, 0.0)
        if time.monotonic() < retry_at:
            log.error(
                "✗ Image %s %s, last %s failed — spawns paused, retry in %.0fs",
                image,
                reason,
                action,
                retry_at - time.monotonic(),
            )
            return True
        return False

    def _pull(self, image: str, gid: int, reason: str) -> bool:
        if self._backing_off(image, reason, "pull"):
            return False
        log.warning("Image %s %s — pulling", image, reason)
        if self._exec(["pull", image]) != 0:
            self._build_retry_at[image] = time.monotonic() + BUILD_RETRY_SECONDS
            log.error(
                "✗ Pull of %s failed — spawns paused for %ds. If the package is private, "
                "`docker login ghcr.io` on the host; for a local build set runner_image "
                "to gh-runner:latest",
                image,
                BUILD_RETRY_SECONDS,
            )
            return False
        after = self._image_state(image, gid)
        if after is not None:
            log.error("✗ Pulled %s but it is still unusable: %s", image, after)
            return False
        log.info("✓ Pulled %s", image)
        return True

    def ensure_image(self, image: str) -> bool:
        """Check the image is present and usable, pulling or building it if not.

        Two ways a runner dies before it ever registers: the image is gone (spawn
        tries to pull a locally-built tag from a registry it was never pushed to)
        or it was built for the wrong docker GID (the runner can't read the
        socket, entrypoint aborts, cleanup removes the evidence).

        Registry images (ghcr.io/...) are pulled. Bare local names are built
        from the mounted context, the development fallback.
        # ponytail: one build context for every pool, so a pool with a custom
        # runner_image just pauses instead of building the wrong Dockerfile.
        """
        image = expand_image(image)
        with self._build_lock:
            gid = _host_docker_gid()
            reason = self._image_state(image, gid)
            if reason is None:
                return True

            if _is_registry_ref(image):
                return self._pull(image, gid, reason)

            if not Path(RUNNER_BUILD_CONTEXT, "Dockerfile").exists():
                log.error(
                    "✗ Image %s %s and no build context at %s — spawns paused (build it "
                    "on the host: ./scripts/build-runner.sh, or use a published image)",
                    image,
                    reason,
                    RUNNER_BUILD_CONTEXT,
                )
                return False

            if self._backing_off(image, reason, "build"):
                return False

            log.warning(
                "Image %s %s — building from %s (takes a few minutes)",
                image,
                reason,
                RUNNER_BUILD_CONTEXT,
            )
            build = ["build", "-t", image, RUNNER_BUILD_CONTEXT]
            # A pool pinned to gh-runner:2.328.0 must get that agent, not the
            # Dockerfile default under a misleading tag.
            pinned = _pinned_runner_version(image)
            if pinned:
                build[1:1] = ["--build-arg", f"RUNNER_VERSION={pinned}"]
                log.info("Building %s with pinned runner agent %s", image, pinned)
            if self._exec(build) != 0:
                self._build_retry_at[image] = time.monotonic() + BUILD_RETRY_SECONDS
                log.error(
                    "✗ Build of %s failed — spawns paused for %ds", image, BUILD_RETRY_SECONDS
                )
                return False

            log.info("✓ Built %s", image)
            return True

    def _pinned(self, image: str) -> str | None:
        """`image` with the registry's digest appended (cached), None if never resolved.

        Proxied jobs share this daemon's image store and can build or tag images; a
        runner started by digest can only be the image the registry serves.
        """
        if "@sha256:" in image:
            return image
        if not _is_registry_ref(image):
            return None
        cached = self._digests.get(image)
        if cached and time.monotonic() - cached[1] < DIGEST_TTL:
            return f"{image}@{cached[0]}"
        digest = resolve_digest(image)
        if digest:
            self._digests[image] = (digest, time.monotonic())
            return f"{image}@{digest}"
        return f"{image}@{cached[0]}" if cached else None

    def spawn_runner(self, pool: PoolConfig) -> bool:
        """Start a new ephemeral runner container."""
        image = expand_image(pool.runner_image)
        if pool.docker_proxy:
            pinned = self._pinned(image)
            if pinned is None:
                self._record(
                    EVENT_SPAWN_FAILED, pool=pool.name, reason=f"no registry digest for {image}"
                )
                return False
            image = pinned
        if not self.ensure_image(image):
            self._record(
                EVENT_SPAWN_FAILED,
                pool=pool.name,
                reason=f"image {image} unusable",
            )
            return False

        uid = uuid.uuid4().hex[:8]
        name = f"{pool.container_prefix}-{uid}"
        log.info("  ▶  Spawning %s", name)

        args = [
            "run",
            "-d",
            "--name",
            name,
            "--restart",
            "no",
            "--network",
            "bridge" if pool.is_main_trusted or pool.isolated else pool.network_mode,
            "--memory",
            pool.memory_limit,
            "--memory-swap",
            pool.memory_limit,
            "--pids-limit",
            "512",
        ]
        if pool.is_main_trusted:
            config = self._main_jit_config(pool, name) if self._main_jit_config else None
            if not config:
                self._record(
                    EVENT_SPAWN_FAILED, pool=pool.name, reason="no main-trusted JIT config"
                )
                return False
            args.extend(
                [
                    "--privileged",
                    "--init",
                    "--entrypoint",
                    "/main-trusted-entrypoint.sh",
                    "-e",
                    f"RORCH_MAIN_JIT_CONFIG={config}",
                ]
            )
        elif pool.isolated:
            # No host socket, no shared caches, no PAT: a one-job registration only.
            config = self._isolated_jit_config(pool, name) if self._isolated_jit_config else None
            if not config:
                self._record(EVENT_SPAWN_FAILED, pool=pool.name, reason="no isolated JIT config")
                return False
            args.extend(["-e", f"RORCH_JIT_CONFIG={config}", "-e", "RORCH_NO_DOCKER=1"])
        elif pool.docker_proxy:
            proxied = self._proxied_runner_args(pool, name)
            if proxied is None:
                return False
            args.extend(proxied)
        else:
            args.extend(self._shared_mounts(pool))

        # exec: jobs run binaries out of the workspace (node_modules/.bin, vendor/bin).
        # A proxied runner has its work dir on a volume instead (_proxied_runner_args).
        if pool.work_tmpfs_enabled and not pool.docker_proxy:
            args.extend(
                [
                    "--tmpfs",
                    f"{RUNNER_WORK_DIR}:rw,exec,size={pool.effective_work_tmpfs_size},"
                    f"uid={RUNNER_UID},gid={RUNNER_GID}",
                ]
            )

        if pool.is_gitea:
            token = self._registration_token(pool) if self._registration_token else None
            if not token:
                self._record(
                    EVENT_SPAWN_FAILED,
                    pool=pool.name,
                    reason="no Gitea registration token",
                )
                return False
            args.extend(
                [
                    "-e",
                    "RORCH_PROVIDER=gitea",
                    "-e",
                    f"GITEA_URL={pool.base_url}",
                    "-e",
                    f"GITEA_RUNNER_REGISTRATION_TOKEN={token}",
                ]
            )
        elif not pool.is_main_trusted and not pool.isolated and not pool.docker_proxy:
            args.extend(["-e", f"GITHUB_PAT={pool.pat}"])

        args.extend(
            [
                "-e",
                f"GITHUB_OWNER={pool.owner}",
                "-e",
                f"GITHUB_REPO={pool.repo}",
                "-e",
                f"RUNNER_NAME={name}",
                "-e",
                f"RUNNER_LABELS={pool.runner_labels}",
            ]
        )
        for var in TOOL_CACHE_ENV:
            args.extend(["-e", f"{var}={TOOL_CACHE_DIR}"])

        # --mount, unlike -v, refuses a missing source instead of creating an
        # empty directory there, so a typo fails the spawn rather than every job.
        if pool.job_started_hook and not pool.is_main_trusted:
            args.extend(
                [
                    "--mount",
                    f"type=bind,src={pool.job_started_hook},dst={JOB_STARTED_HOOK_PATH},readonly",
                    "-e",
                    f"ACTIONS_RUNNER_HOOK_JOB_STARTED={JOB_STARTED_HOOK_PATH}",
                ]
            )

        if pool.cpu_limit > 0:
            args.extend(["--cpus", str(pool.cpu_limit)])

        args.append(image)
        code = self._exec(args)

        cpu_info = f" cpus={pool.cpu_limit}" if pool.cpu_limit > 0 else " cpus=unlimited"
        if code == 0:
            log.info("  ✓  Started %s  (mem=%s%s)", name, pool.memory_limit, cpu_info)
            self._record(EVENT_SPAWN, container=name, pool=pool.name, reason=pool.display)
            return True
        log.error("  ✗  Failed to start %s", name)
        self._record(
            EVENT_SPAWN_FAILED, container=name, pool=pool.name, reason=f"docker run exit {code}"
        )
        return False

    def _proxied_runner_args(self, pool: PoolConfig, name: str) -> list[str] | None:
        """Mounts and registration for a runner that reaches Docker only through the proxy.

        Its work dir is a volume the runner owns, so the proxy can hand subpaths of it to
        `container:` jobs and Docker actions. GitHub runners register with a one-job JIT
        config; a Gitea runner still gets its registration token (gitea-runner has no
        JIT mode), which the proxy keeps other jobs from reading.
        """
        socket = self._proxy_socket(pool, name)
        if socket is None:
            return None
        volume = f"rorch-work-{name}"
        create = ["volume", "create", "--label", f"{OWNER_LABEL}={name}"]
        if pool.work_tmpfs_enabled:
            size = pool.effective_work_tmpfs_size
            create += ["--driver", "local", "--opt", "type=tmpfs", "--opt", "device=tmpfs"]
            create += ["--opt", f"o=size={size},uid={RUNNER_UID},gid={RUNNER_GID}"]
        _, code = self._capture([*create, volume])
        if code != 0:
            self._record(EVENT_SPAWN_FAILED, pool=pool.name, reason="work volume not created")
            return None
        args = [
            "--mount",
            f"type=volume,src={volume},dst={RUNNER_WORK_DIR}",
            "--mount",
            f"type=bind,src={Path(socket).parent},dst={PROXY_DIR_IN_RUNNER},readonly",
            "--mount",
            f"type=bind,src={socket},dst={DOCKER_SOCKET}",
            "-e",
            f"DOCKER_HOST=unix://{PROXY_DIR_IN_RUNNER}/docker.sock",
            *self._shared_mounts(pool, with_socket=False),
        ]
        if pool.is_gitea:
            return args
        config = self._isolated_jit_config(pool, name) if self._isolated_jit_config else None
        if not config:
            self._record(EVENT_SPAWN_FAILED, pool=pool.name, reason="no JIT config")
            return None
        return [*args, "-e", f"RORCH_JIT_CONFIG={config}"]

    def _proxy_socket(self, pool: PoolConfig, name: str) -> str | None:
        """Ask the proxy for this runner's socket and wait until it is open."""
        directory = Path(PROXY_DIR) / name
        socket = directory / "docker.sock"
        try:
            directory.mkdir(mode=0o755, parents=False, exist_ok=True)
        except OSError as exc:
            log.error("  ✗  No proxy directory for %s: %s", name, exc)
            self._record(EVENT_SPAWN_FAILED, pool=pool.name, reason="no docker proxy directory")
            return None
        deadline = time.monotonic() + PROXY_SOCKET_WAIT
        while not socket.is_socket():
            if time.monotonic() > deadline:
                log.error("  ✗  Docker proxy opened no socket for %s", name)
                self._record(EVENT_SPAWN_FAILED, pool=pool.name, reason="docker proxy not running")
                return None
            time.sleep(0.2)
        return str(socket)

    def _shared_mounts(self, pool: PoolConfig, *, with_socket: bool = True) -> list[str]:
        cache_base = f"/opt/runner-cache/{pool.container_prefix}"
        # A proxied pool's toolcache is its own, like its package caches: the host-wide
        # one is writable by every job of every pool.
        tool_cache = TOOL_CACHE_DIR if with_socket else f"{cache_base}/toolcache"
        args = ["-v", f"{DOCKER_SOCKET}:{DOCKER_SOCKET}"] if with_socket else []
        args += ["-v", f"{tool_cache}:{TOOL_CACHE_DIR}"]
        for host_dir, container_dir in self._CACHE_MOUNTS:
            args.extend(["-v", f"{cache_base}/{host_dir}:{container_dir}"])
        return args

    def prune_images(self, until: str = "24h", all_unused: bool = True) -> None:
        """Remove unused images older than the given threshold.

        With all_unused=True (default), removes both dangling images and tagged
        images not referenced by any container. The until filter protects images
        created more recently than the threshold.
        """
        args = ["image", "prune"]
        if all_unused:
            args.append("-a")
        args.extend(["-f", "--filter", f"until={until}", "--filter", f"label!={KEEP_LABEL}"])
        out, code = self._capture(args)
        if code == 0 and out:
            log.info("🧹 Image prune: %s", out)

    def prune_build_cache(self, until: str = "24h") -> None:
        """Remove build cache entries older than the given threshold."""
        out, code = self._capture(["builder", "prune", "-f", "--filter", f"until={until}"])
        if code == 0 and out:
            log.info("🧹 Build cache prune: %s", out)

    def prune_networks(self, until: str = "30m") -> None:
        """Remove networks no container uses, once older than ``until``.

        Every job with service containers gets its own bridge network
        (``github_network_*``, or a compose project's), and a cancelled or
        crashed job leaves it behind. Docker's default address pools hold only
        about 30 bridges; once they are used up every new job fails with "Docker
        network create failed". ``until`` spares a job that has created its
        network but not yet attached its first container.
        """
        out, code = self._capture(["network", "prune", "-f", "--filter", f"until={until}"])
        if code == 0 and out:
            log.info("🧹 Network prune: %s", " ".join(out.split()))

    def prune_volumes(self, max_age_hours: float = 5.0) -> None:
        """Remove dangling volumes older than max_age_hours."""
        out, _ = self._capture(["volume", "ls", "--filter", "dangling=true", "-q"])
        if not out:
            return

        vol_ids = [v for v in out.split("\n") if v]
        if not vol_ids:
            return

        now = datetime.now(tz=UTC)
        to_remove: list[str] = []
        for vid in vol_ids:
            inspect_out, code = self._capture(["volume", "inspect", vid])
            if code != 0:
                continue
            try:
                info = json.loads(inspect_out)
                created = info[0]["CreatedAt"] if isinstance(info, list) else info["CreatedAt"]
                # Docker returns e.g. "2026-04-04T06:12:34+00:00" or "2026-04-04T06:12:34Z"
                created_dt = datetime.fromisoformat(created.replace("Z", "+00:00"))
                age_hours = (now - created_dt).total_seconds() / 3600
                if age_hours >= max_age_hours:
                    to_remove.append(vid)
            except Exception:
                continue

        if not to_remove:
            return

        log.info(
            "🧹 Removing %d dangling volume(s) older than %.0fh", len(to_remove), max_age_hours
        )

        def rm_vol(vid: str) -> None:
            _, code = self._capture(["volume", "rm", vid])
            if code == 0:
                log.info("🧹 Removed volume %s", vid)

        self._run_parallel(rm_vol, to_remove, timeout=15)

    @staticmethod
    def _run_parallel[T](
        fn: Callable[[T], None], items: list[T], timeout: float = 15
    ) -> set[Future[None]]:
        """Run cleanup operations and return any futures still pending at the deadline."""
        if not items:
            return set()

        def run(item: T) -> None:
            try:
                fn(item)
            except Exception:
                log.error("Docker cleanup operation failed", exc_info=True)

        executor = ThreadPoolExecutor(
            max_workers=min(MAX_DOCKER_CLEANUP_WORKERS, len(items)),
            thread_name_prefix="docker-cleanup",
        )
        futures = [executor.submit(run, item) for item in items]
        _, pending = wait(futures, timeout=timeout)
        if pending:
            log.warning("%d Docker cleanup operation(s) exceeded %.1fs", len(pending), timeout)
        executor.shutdown(wait=False, cancel_futures=True)
        return pending

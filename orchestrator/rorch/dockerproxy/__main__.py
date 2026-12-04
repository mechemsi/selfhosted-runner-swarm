# Copyright (c) 2026 Mechemsi. All rights reserved.
# Licensed under the MIT License. See LICENSE file in the project root.

"""python -m rorch.dockerproxy: one filtered socket per runner directory.

The orchestrator makes `<RORCH_PROXY_DIR>/<runner name>/` before it starts a
runner on a docker_proxy pool; this process opens `docker.sock` in it and
serves that runner only. When the runner container has been gone for
GONE_GRACE seconds, the socket and directory are removed, together with every
container, network and volume that still carries the runner's owner label.
"""

import asyncio
import contextlib
import logging
import os
import re
import signal
import time
from pathlib import Path
from typing import Any

from rorch.dockerproxy.daemon import Daemon
from rorch.dockerproxy.policy import HOST_DOCKER_SOCKETS, OWNER_LABEL, WORK_DIR, Policy, Runner
from rorch.dockerproxy.server import Proxy

log = logging.getLogger("rorch.dockerproxy")

PROXY_DIR = os.environ.get("RORCH_PROXY_DIR", "/run/rorch-docker")
DAEMON_SOCKET = os.environ.get("RORCH_PROXY_DAEMON", "/var/run/docker.sock")
SOCKET_NAME = "docker.sock"
RUNNER_NAME = re.compile(r"^gh-runner-[a-z0-9_.-]+$")
SCAN_SECONDS = 1.0
GC_SECONDS = 30.0
GONE_GRACE = 120.0


def runner_from_inspect(name: str, socket_path: str, info: dict[str, Any]) -> Runner | None:
    """What this runner container may mount, read from its own mounts.

    None if `info` is not an orchestrator-made runner (a job's container wearing
    a runner's name carries an owner label; the orchestrator's never do).
    """
    labels = (info.get("Config") or {}).get("Labels") or {}
    if OWNER_LABEL in labels:
        return None
    work_volume, host_binds = "", {}
    for mount in info.get("Mounts") or []:
        if mount.get("Type") == "volume" and mount.get("Destination") == WORK_DIR:
            work_volume = str(mount.get("Name", ""))
        elif mount.get("Type") == "bind":
            source = str(mount.get("Source", ""))
            if not source.startswith(PROXY_DIR + "/") and source not in HOST_DOCKER_SOCKETS:
                host_binds[str(mount.get("Destination", ""))] = source
    return Runner(
        name=name,
        socket_host_path=socket_path,
        work_volume=work_volume,
        image=str(info.get("Image", "")),
        host_binds=frozenset(host_binds.items()),
    )


class RunnerSocket:
    """One runner's listener; learns the runner's mounts once its container exists."""

    def __init__(self, name: str, daemon: Daemon) -> None:
        self.name = name
        self.daemon = daemon
        self.directory = Path(PROXY_DIR) / name
        self.socket_path = str(self.directory / SOCKET_NAME)
        self.runner = Runner(name=name, socket_host_path=self.socket_path)
        self.known = False
        self.server: asyncio.Server | None = None

    async def start(self, gid: int) -> None:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(self.socket_path)
        self.server = await asyncio.start_unix_server(self.handle, path=self.socket_path)
        os.chown(self.socket_path, 0, gid)
        os.chmod(self.socket_path, 0o660)
        log.info("serving %s", self.name)

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        if not self.known:
            await self.learn()
        await Proxy(Policy(self.runner, self.daemon), self.daemon.open).handle(reader, writer)

    async def learn(self) -> bool:
        """Whether the runner container exists (and its mounts are now known)."""
        try:
            info = await self.daemon.inspect("containers", self.name)
        except Exception:
            log.exception("[%s] runner lookup failed", self.name)
            return True
        if info is None:
            return False
        runner = runner_from_inspect(self.name, self.socket_path, info)
        if runner is not None:
            self.runner, self.known = runner, True
        return True

    async def stop(self) -> None:
        if self.server is not None:
            self.server.close()
        with contextlib.suppress(FileNotFoundError):
            os.unlink(self.socket_path)
        with contextlib.suppress(OSError):
            self.directory.rmdir()
        removed = await self.daemon.remove_owned(self.name)
        log.info("stopped %s (removed %d leftover objects)", self.name, removed)


class Manager:
    def __init__(self, daemon: Daemon) -> None:
        self.daemon = daemon
        self.sockets: dict[str, RunnerSocket] = {}
        self.gid = os.stat(DAEMON_SOCKET).st_gid

    async def scan(self) -> None:
        present = {
            entry.name
            for entry in os.scandir(PROXY_DIR)
            if entry.is_dir(follow_symlinks=False) and RUNNER_NAME.match(entry.name)
        }
        for name in sorted(present - set(self.sockets)):
            sock = RunnerSocket(name, self.daemon)
            try:
                await sock.start(self.gid)
            except OSError:
                log.exception("[%s] could not open its socket", name)
                continue
            self.sockets[name] = sock
        for name in sorted(set(self.sockets) - present):
            await self.sockets.pop(name).stop()

    async def collect(self) -> None:
        """Close the sockets of runners whose container is gone."""
        for name, sock in list(self.sockets.items()):
            try:
                age = time.time() - sock.directory.stat().st_mtime
            except FileNotFoundError:
                age = GONE_GRACE
            if age < GONE_GRACE or await sock.learn():
                continue
            await self.sockets.pop(name).stop()

    async def run(self, stop: asyncio.Event) -> None:
        os.makedirs(PROXY_DIR, exist_ok=True)
        last_gc = 0.0
        while not stop.is_set():
            try:
                await self.scan()
                if time.monotonic() - last_gc >= GC_SECONDS:
                    last_gc = time.monotonic()
                    await self.collect()
            except Exception:
                log.exception("scan failed")
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), SCAN_SECONDS)
        for sock in self.sockets.values():
            if sock.server is not None:
                sock.server.close()


async def main() -> None:
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    log.info("rorch docker proxy: %s -> %s", PROXY_DIR, DAEMON_SOCKET)
    await Manager(Daemon(DAEMON_SOCKET)).run(stop)


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s", datefmt="%H:%M:%S"
    )
    asyncio.run(main())

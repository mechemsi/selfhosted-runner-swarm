# Copyright (c) 2026 Mechemsi. All rights reserved.
# Licensed under the MIT License. See LICENSE file in the project root.

"""Graceful age-based cleanup using DockerClient's bounded reaper."""

import logging
from collections.abc import Callable
from typing import override

from rorch.config import PoolConfig
from rorch.docker_client import (
    BUSY_RUNNER_MAX_MINUTES,
    DOCKER_CLEANUP_COMMAND_TIMEOUT,
    RUNNER_DIR,
    DockerClient,
    _parse_running_minutes,
)
from rorch.store import EVENT_AGED_BUSY_SPARED, EVENT_AGED_DRAIN, Store

log = logging.getLogger(__name__)
EXITED_AGE = -1.0


class DrainingDockerClient(DockerClient):
    """Stop admission at the idle limit and let the runner exit on its own."""

    def __init__(
        self,
        store: Store | None = None,
        registration_token: Callable[[PoolConfig], str | None] | None = None,
        main_jit_config: Callable[[PoolConfig, str], str | None] | None = None,
    ) -> None:
        super().__init__(store, registration_token, main_jit_config)
        self._aged_draining: set[str] = set()
        self._drain_github: Callable[[str], bool] | None = None

    @override
    def cleanup_aged(
        self,
        prefix: str,
        max_minutes: int,
        exclude: frozenset[str] = frozenset(),
        *,
        drain_github: Callable[[str], bool] | None = None,
    ) -> None:
        if not self._aged_sweep_lock.acquire(blocking=False):
            return
        try:
            if any(not future.done() for future in self._aged_pending):
                return
            # Timed-out workers must keep their original pool configuration.
            self._drain_github = drain_github
            self._cleanup_aged(prefix, max_minutes, exclude)
        finally:
            self._aged_sweep_lock.release()

    @override
    def _aged_candidates(
        self, prefix: str, max_minutes: int, exclude: frozenset[str]
    ) -> dict[str, float] | None:
        if max_minutes <= 0 and not self._aged_draining:
            return {}
        out, code = self._capture(
            [
                "ps",
                "--all",
                "--filter",
                f"name=^{prefix}-",
                "--format",
                "{{.Names}}\t{{.RunningFor}}\t{{.State}}",
            ],
            timeout=DOCKER_CLEANUP_COMMAND_TIMEOUT,
        )
        if code != 0:
            return None

        candidates: dict[str, float] = {}
        present: set[str] = set()
        for line in out.splitlines():
            parts = line.split("\t")
            if len(parts) != 3:
                continue
            name, running_for, state = parts
            present.add(name)
            if name in exclude:
                continue
            if state == "exited" and name in self._aged_draining:
                candidates[name] = EXITED_AGE
            if max_minutes <= 0:
                continue
            minutes = _parse_running_minutes(running_for)
            if (
                state == "running"
                and minutes is not None
                and minutes >= min(max_minutes, BUSY_RUNNER_MAX_MINUTES)
            ):
                candidates[name] = minutes
        disappeared = {
            name
            for name in self._aged_draining
            if name.startswith(f"{prefix}-") and name not in present
        }
        self._aged_draining.difference_update(disappeared)
        return candidates

    @override
    def _reap_aged(self, name: str, minutes: float, idle_limit: int) -> None:
        if minutes == EXITED_AGE:
            # Docker rejects an ordinary rm if the runner has started again.
            self._capture(["rm", "-v", name], timeout=DOCKER_CLEANUP_COMMAND_TIMEOUT)
        elif minutes >= BUSY_RUNNER_MAX_MINUTES:
            super()._reap_aged(name, minutes, max(idle_limit, BUSY_RUNNER_MAX_MINUTES))
        else:
            self._drain_idle_runner(name, idle_limit)

    @override
    def _aged_idle_removal(self, name: str, idle_limit: int) -> tuple[str, str] | None:
        if name in self._aged_draining:
            return None
        if idle_limit > BUSY_RUNNER_MAX_MINUTES:
            provider = self._runner_provider(name)
            if provider == "github" and self._drain_github is not None:
                self._drain_runner(name, idle_limit)
            if provider != "gitea":
                return None
        return super()._aged_idle_removal(name, idle_limit)

    def _drain_idle_runner(self, name: str, idle_limit: int) -> None:
        self._aged_uninspected.discard(name)
        running_job = self.has_running_job(name)
        if running_job is True and name not in self._aged_busy_spared:
            reason = f"running a job past the {idle_limit}m idle ceiling"
            log.info("Aged: sparing %s, %s", name, reason)
            self._record_aged(EVENT_AGED_BUSY_SPARED, name, reason)
            self._aged_busy_spared.add(name)
        elif (
            running_job is False
            and name not in self._aged_draining
            and self._drain_github is not None
            and self._runner_provider(name) == "github"
        ):
            self._drain_runner(name, idle_limit)

    def _drain_runner(self, name: str, idle_limit: int) -> None:
        # Deregistration can take the runner out of GitHub's online inventory
        # while it is still processing an assignment.
        self._aged_draining.add(name)
        requested = False
        try:
            if self._drain_github is not None:
                requested = self._drain_github(name)
        finally:
            if not requested:
                self._aged_draining.discard(name)
        if requested:
            reason = f"exceeded {idle_limit}m idle ceiling"
            self._record_aged(EVENT_AGED_DRAIN, name, reason)
            log.info("Requested drain of aged runner %s: %s", name, reason)

    @override
    def cleanup_stuck(self, prefix: str, online_names: set[str], timeout_minutes: int = 8) -> None:
        super().cleanup_stuck(prefix, online_names | self._aged_draining, timeout_minutes)

    def _runner_provider(self, name: str) -> str | None:
        provider, code = self._capture(
            [
                "exec",
                "--user",
                "runner",
                "--workdir",
                RUNNER_DIR,
                name,
                "sh",
                "-c",
                'printf "%s" "${RORCH_PROVIDER:-github}"',
            ],
            timeout=DOCKER_CLEANUP_COMMAND_TIMEOUT,
        )
        return provider if code == 0 else None

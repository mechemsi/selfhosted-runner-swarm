# Copyright (c) 2026 Mechemsi. All rights reserved.
# Licensed under the MIT License. See LICENSE file in the project root.

"""Characterization tests for the daemon loop in rorch.__main__.

main() runs until its stop event is set, so each test hands it one whose first wait sets it:
exactly one tick happens.
Everything with I/O (GitHub, Docker, the store, the dashboard server) is a MagicMock;
config, pools and the resolved EffectiveConfig are the real types.
"""

import signal
import threading
from dataclasses import replace
from pathlib import Path
from unittest.mock import MagicMock

import pytest

import rorch.__main__ as daemon
from rorch.aged_runners import DrainingDockerClient
from rorch.config import PoolConfig
from rorch.docker_client import ORCHESTRATOR_CONTAINER
from rorch.errors import DockerInventoryError
from rorch.federation import (
    PEER_PATH,
    Federation,
    FederationConfig,
    PeerConfig,
    create_peer_app,
    slot_for,
    validate_snapshot,
)
from rorch.hostmetrics import HostMetrics
from rorch.resolver import EffectiveConfig
from rorch.scaler import GLOBAL_CONTAINER_PREFIX
from rorch.store import PoolState


class _OneTickStop(threading.Event):
    """Records the loop's sleep and stops main() after the first tick."""

    def __init__(self, sleeps: list[float]) -> None:
        super().__init__()
        self._sleeps = sleeps

    def wait(self, timeout: float | None = None) -> bool:
        self._sleeps.append(timeout or 0.0)
        self.set()
        return True


class Wired:
    """The mocks main() was wired with, plus the resolved config it will see."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, pools: list[PoolConfig]) -> None:
        self.pools = pools
        self.effective = EffectiveConfig(
            pools=pools,
            max_total_runners=7,
            max_runner_lifetime=60,
            paused=False,
            states={pools[0].name: PoolState(draining=True)},
            protected=frozenset({"gh-runner-keep-me"}),
        )
        self.store = MagicMock(name="store")
        self.github = MagicMock(name="github")
        self.github.is_public_repo.return_value = False
        self.docker = MagicMock(name="docker")
        self.scaler = MagicMock(name="scaler")
        self.resolver = MagicMock(name="resolver")
        self.resolver.resolve.side_effect = lambda: self.effective
        self.server_start = MagicMock(name="server.start")
        self.sleeps: list[float] = []

        for name, value in {
            "load_config": lambda: pools,
            "validate_pools": lambda _pools: None,
            "load_max_total_runners": lambda: 7,
            "load_max_runner_lifetime": lambda: 60,
            "load_ci_container_max_age": lambda: 360,
            "load_ci_container_patterns": lambda: (),
            "open_store": lambda _url: self.store,
            "ConfigResolver": lambda *_args: self.resolver,
            "TrustedRunnerClient": lambda **_kwargs: self.github,
            "DrainingDockerClient": lambda **_kwargs: self.docker,
            "PoolScaler": lambda *_args, **_kwargs: self.scaler,
        }.items():
            monkeypatch.setattr(daemon, name, value)
        monkeypatch.setattr(daemon.server, "start", self.server_start)
        monkeypatch.setattr(daemon.server, "resolve_token", lambda _store: "token")
        monkeypatch.setattr(daemon.server, "resolve_readonly_token", lambda: "readonly")

    def run_one_tick(self) -> None:
        daemon.main(stop=_OneTickStop(self.sleeps))


@pytest.fixture
def wired(monkeypatch: pytest.MonkeyPatch, pool: PoolConfig, org_pool: PoolConfig) -> Wired:
    # POLL_INTERVAL=900 makes prune_every 1, so housekeeping runs on the first tick.
    monkeypatch.setenv("POLL_INTERVAL", "900")
    monkeypatch.delenv("RORCH_DB", raising=False)
    monkeypatch.delenv("HISTORY_RETENTION_DAYS", raising=False)
    return Wired(monkeypatch, [pool, org_pool])


def test_ticks_every_pool_with_its_state_then_sleeps(wired: Wired) -> None:
    wired.run_one_tick()

    # Pools tick concurrently, so completion order is not defined.
    ticked = {call.args[0].name: call.args[1] for call in wired.scaler.tick.call_args_list}
    assert ticked == {
        wired.pools[0].name: PoolState(draining=True),
        wired.pools[1].name: PoolState(),
    }
    assert wired.sleeps == [900]


def test_scaler_gets_the_effective_global_cap(wired: Wired) -> None:
    wired.run_one_tick()

    assert wired.scaler.max_total_runners == 7


def test_paused_skips_pool_ticks_but_still_cleans_up(wired: Wired) -> None:
    wired.effective = replace(wired.effective, paused=True)

    wired.run_one_tick()

    wired.scaler.tick.assert_not_called()
    wired.docker.cleanup_aged.assert_called_once()


def test_one_failing_pool_does_not_stop_the_others(wired: Wired) -> None:
    wired.scaler.tick.side_effect = [RuntimeError("boom"), None]

    wired.run_one_tick()

    assert wired.scaler.tick.call_count == 2


def test_aged_cleanup_spares_the_orchestrator_and_protected_containers(wired: Wired) -> None:
    wired.run_one_tick()

    wired.docker.cleanup_aged.assert_called_once_with(
        GLOBAL_CONTAINER_PREFIX,
        60,
        exclude=frozenset({ORCHESTRATOR_CONTAINER, "gh-runner-keep-me"}),
    )


@pytest.mark.regression
def test_maintenance_leaves_live_github_registration_intact(
    wired: Wired, monkeypatch: pytest.MonkeyPatch
) -> None:
    name = f"{wired.pools[0].container_prefix}-aaaaaaaa"
    commands: list[list[str]] = []

    def capture(args: list[str], *, timeout: float | None = None) -> tuple[str, int]:
        if args[0] == "ps":
            return f"{name}\t8 hours\trunning", 0
        commands.append(args)
        if args[0] == "top":
            return "UID PID CMD\n1000 2 /bin/Runner.Listener", 0
        return "github", 0

    docker = DrainingDockerClient()
    monkeypatch.setattr(docker, "_capture", capture)
    runtime = MagicMock(docker=docker, github=wired.github)
    daemon._cleanup(runtime, replace(wired.effective, max_runner_lifetime=480, paused=True))

    assert runtime.github.mock_calls == []
    assert [args[0] for args in commands if args[0] in {"top", "rm"}] == ["top"]


def test_failed_aged_cleanup_does_not_stop_the_loop(wired: Wired) -> None:
    wired.docker.cleanup_aged.side_effect = RuntimeError("docker down")

    wired.run_one_tick()

    assert wired.sleeps == [900]


def test_every_tick_prunes_unused_networks(wired: Wired) -> None:
    wired.run_one_tick()

    wired.docker.prune_networks.assert_called_once_with()


def test_failed_network_prune_does_not_stop_the_loop(wired: Wired) -> None:
    wired.docker.prune_networks.side_effect = RuntimeError("docker down")

    wired.run_one_tick()

    assert wired.sleeps == [900]


def test_housekeeping_prunes_docker_and_history(wired: Wired) -> None:
    wired.run_one_tick()

    wired.docker.prune_images.assert_called_once_with()
    wired.docker.prune_build_cache.assert_called_once_with()
    wired.docker.prune_volumes.assert_called_once_with()
    wired.store.prune.assert_called_once_with(14)
    wired.store.prune_idempotency.assert_called_once_with()


def test_housekeeping_reaps_leftover_ci_containers(wired: Wired) -> None:
    wired.run_one_tick()

    wired.docker.cleanup_ci_containers.assert_called_once_with(360, ())


def test_failed_ci_container_cleanup_still_prunes(wired: Wired) -> None:
    wired.docker.cleanup_ci_containers.side_effect = RuntimeError("docker down")

    wired.run_one_tick()

    wired.docker.prune_images.assert_called_once_with()


def test_failed_docker_prune_still_prunes_history(wired: Wired) -> None:
    wired.docker.prune_images.side_effect = RuntimeError("docker down")

    wired.run_one_tick()

    wired.docker.prune_volumes.assert_not_called()
    wired.store.prune.assert_called_once_with(14)


def test_housekeeping_waits_for_its_interval(wired: Wired, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("POLL_INTERVAL", "15")

    wired.run_one_tick()

    wired.docker.prune_images.assert_not_called()
    wired.store.prune.assert_not_called()


def test_builds_each_runner_image_once_before_the_first_tick(wired: Wired) -> None:
    wired.run_one_tick()

    built = sorted(call.args[0] for call in wired.docker.ensure_image.call_args_list)
    assert built == sorted({p.runner_image for p in wired.pools})


def test_starts_the_dashboard_when_a_store_exists(wired: Wired) -> None:
    wired.run_one_tick()

    wired.server_start.assert_called_once()
    deps = wired.server_start.call_args.args[0]
    assert deps.store is wired.store
    assert (deps.token, deps.readonly_token) == ("token", "readonly")


def test_without_a_store_no_dashboard_and_no_history_prune(
    wired: Wired, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("RORCH_DB", "off")

    wired.run_one_tick()

    wired.server_start.assert_not_called()
    wired.store.prune.assert_not_called()
    wired.docker.prune_images.assert_called_once_with()


def test_failed_history_prune_does_not_stop_the_loop(wired: Wired) -> None:
    wired.store.prune.side_effect = RuntimeError("db gone")

    wired.run_one_tick()

    assert wired.sleeps == [900]


def test_banner_never_logs_any_part_of_a_pat(
    wired: Wired, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("INFO")

    wired.run_one_tick()

    for pool in wired.pools:
        assert pool.pat[:8] not in caplog.text
    assert "PAT: SET" in caplog.text


def test_concurrency_settings_are_clamped(wired: Wired, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("POOL_TICK_WORKERS", "0")
    monkeypatch.setenv("GITHUB_MAX_CONCURRENT_REQUESTS", "not-a-number")

    runtime = daemon._build_runtime()

    assert runtime.pool_tick_workers == 1
    assert runtime.github_concurrency == daemon.DEFAULT_MAX_CONCURRENT_REQUESTS


def test_tick_workers_default_to_one_per_pool(
    wired: Wired, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("POOL_TICK_WORKERS", raising=False)
    pools = [replace(wired.pools[0], name=f"p{i}") for i in range(11)]
    monkeypatch.setattr(daemon, "load_config", lambda: pools)

    runtime = daemon._build_runtime()

    assert runtime.pool_tick_workers == 11


def test_stopping_shuts_the_dashboard_server_down(wired: Wired) -> None:
    wired.run_one_tick()

    wired.server_start.return_value.stop.assert_called_once_with()


def test_sigterm_and_sigint_request_a_clean_stop() -> None:
    previous = {sig: signal.getsignal(sig) for sig in (signal.SIGTERM, signal.SIGINT)}
    try:
        for sig in previous:
            stop = threading.Event()
            daemon._stop_on_signals(stop)
            signal.raise_signal(sig)
            assert stop.is_set(), sig
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)


class TestFederationWiring:
    CONFIG = "federation:\n  enabled: true\n  peers:\n    - name: pve3\n      url: http://p:8081\n"

    def test_peers_without_token_disable_federation(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.chdir(tmp_path)
        (tmp_path / "config.yml").write_text(self.CONFIG)
        monkeypatch.delenv("RORCH_PEER_TOKEN", raising=False)
        assert daemon._build_federation() is None
        monkeypatch.setenv("RORCH_PEER_TOKEN", "tok")
        federation = daemon._build_federation()
        assert federation is not None and federation.config.enabled

    def test_refresh_publishes_non_personal_pool_counts(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pool: PoolConfig
    ) -> None:
        monkeypatch.chdir(tmp_path)
        (tmp_path / "config.yml").write_text(self.CONFIG)
        monkeypatch.setenv("RORCH_PEER_TOKEN", "tok")
        federation = daemon._build_federation()
        assert federation is not None
        federation.fetch = MagicMock(side_effect=TimeoutError("down"))
        personal = replace(pool, name="personal", repo="", scope="personal")
        runtime = MagicMock(pools=[replace(pool, instance="orch")], federation=federation)
        runtime.scaler.pool_counts.return_value = {
            pool.name: {"running": 2, "busy": 1, "max_runners": 5},
            "personal": {"running": 1, "busy": 0, "max_runners": 3},
        }
        runtime.docker.running_containers.return_value = ["a", "b"]
        effective = MagicMock(pools=[pool, personal], max_total_runners=6)
        daemon._refresh_federation(runtime, effective)
        own = federation.own()
        assert own is not None
        assert own["instance"] == "orch" and own["global_free"] == 4
        assert list(own["pools"]) == [pool.name]
        state = daemon._host_state(runtime)
        assert state["federation"]["peers"][0]["error"] == "down"

    def test_refresh_withdraws_peer_capacity_until_inventory_recovers(
        self, pool: PoolConfig, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        metrics = HostMetrics(
            cores=4, cpu_count=4, load1=0, mem_total_mb=0, mem_available_mb=0, temp_c=None
        )
        monkeypatch.setattr(daemon.hostmetrics, "read", lambda: metrics)
        fetch = MagicMock(side_effect=TimeoutError("down"))
        config = FederationConfig(enabled=True, peers=(PeerConfig("pve3", "http://p:8081"),))
        federation = Federation(config, "tok", fetch=fetch)
        runtime = MagicMock(pools=[replace(pool, instance="orch")], federation=federation)
        runtime.scaler.pool_counts.return_value = {
            pool.name: {"running": 2, "busy": 1, "max_runners": 5},
        }
        runtime.docker.running_containers.side_effect = [
            ["a", "b"],
            DockerInventoryError("docker ps failed"),
            ["a", "b"],
        ]
        effective = MagicMock(pools=[pool], max_total_runners=6)
        client = create_peer_app(federation).test_client()
        headers = {"Authorization": "Bearer tok"}

        daemon._refresh_federation(runtime, effective)
        healthy = validate_snapshot(client.get(PEER_PATH, headers=headers).get_json())
        healthy_slot = slot_for(healthy, pool.name, config.max_temp_c)
        assert healthy_slot is not None and healthy_slot.capacity == 4

        daemon._refresh_federation(runtime, effective)
        response = client.get(PEER_PATH, headers=headers)
        assert response.status_code == 200
        unavailable = validate_snapshot(response.get_json())
        assert unavailable["global_free"] == 0
        assert slot_for(unavailable, pool.name, config.max_temp_c) is None
        assert fetch.call_count == 2

        daemon._refresh_federation(runtime, effective)
        recovered = validate_snapshot(client.get(PEER_PATH, headers=headers).get_json())
        assert recovered["global_free"] == 4
        assert slot_for(recovered, pool.name, config.max_temp_c) == healthy_slot

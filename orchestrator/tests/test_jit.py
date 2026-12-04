# Copyright (c) 2026 Mechemsi. All rights reserved.
# Licensed under the MIT License. See LICENSE file in the project root.

"""`jit: true` on ordinary socket pools: one-job registration, no PAT in the runner."""

from contextlib import closing
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from rorch.config import PoolConfig, load_config, validation_errors, validation_warnings
from rorch.docker_client import DockerClient
from rorch.resolver import ConfigResolver
from rorch.store import Store


def _spawn_args(pool: PoolConfig, monkeypatch: pytest.MonkeyPatch, jit: Mock) -> list[str]:
    client = DockerClient(isolated_jit_config=jit)
    launch = Mock(return_value=0)
    monkeypatch.setattr(client, "ensure_image", Mock(return_value=True))
    monkeypatch.setattr(client, "_exec", launch)
    assert client.spawn_runner(pool)
    return launch.call_args.args[0]


def test_default_pool_keeps_the_pat_and_registers_itself(
    pool: PoolConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    jit = Mock(return_value="jit-fixture")
    args = _spawn_args(pool, monkeypatch, jit)

    assert f"GITHUB_PAT={pool.pat}" in args
    assert not any(arg.startswith("RORCH_JIT_CONFIG=") for arg in args)
    assert "/var/run/docker.sock:/var/run/docker.sock" in args
    jit.assert_not_called()


def test_jit_pool_keeps_socket_and_caches_but_gets_no_pat(
    pool: PoolConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    jit = Mock(return_value="jit-fixture")
    jit_pool = replace(pool, jit=True)
    args = _spawn_args(jit_pool, monkeypatch, jit)
    joined = " ".join(args)

    assert "RORCH_JIT_CONFIG=jit-fixture" in args
    assert pool.pat not in joined
    assert not any(arg.startswith("GITHUB_PAT=") for arg in args)
    assert "RORCH_NO_DOCKER=1" not in args
    assert "/var/run/docker.sock:/var/run/docker.sock" in args
    assert any(arg.startswith("/opt/hostedtoolcache:") for arg in args)
    assert any(arg.startswith("/opt/runner-cache/") for arg in args)
    assert args[args.index("--network") + 1] == pool.network_mode
    jit.assert_called_once_with(jit_pool, args[args.index("--name") + 1])


def test_jit_pool_does_not_start_without_a_jit_config(
    pool: PoolConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = DockerClient(isolated_jit_config=Mock(return_value=None))
    launch = Mock(return_value=0)
    monkeypatch.setattr(client, "ensure_image", Mock(return_value=True))
    monkeypatch.setattr(client, "_exec", launch)

    assert not client.spawn_runner(replace(pool, jit=True))
    launch.assert_not_called()


def test_personal_pool_registers_each_repository_runner_just_in_time(
    personal_pool: PoolConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    jit = Mock(return_value="jit-fixture")
    repo_pool = replace(personal_pool, jit=True).for_repository("app")
    args = _spawn_args(repo_pool, monkeypatch, jit)

    assert repo_pool.jit is True
    assert repo_pool.api_runners_path == "/repos/test-user/app/actions/runners"
    assert "RORCH_JIT_CONFIG=jit-fixture" in args
    assert not any(arg.startswith("GITHUB_PAT=") for arg in args)


def test_jit_loads_per_pool_and_from_defaults(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "config.yml"
    path.write_text("""
defaults:
  jit: true
pools:
  - name: inherits
    owner: test-org
    repo: app
  - name: opts-out
    owner: test-org
    repo: other
    jit: false
""")
    monkeypatch.setenv("GITHUB_PAT", "fake")

    inherits, opts_out = load_config(str(path))
    assert inherits.jit is True
    assert opts_out.jit is False
    assert validation_errors([inherits, opts_out]) == []


def test_jit_is_off_unless_configured(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "config.yml"
    path.write_text("pools:\n  - name: app\n    owner: test-org\n    repo: app\n")
    monkeypatch.setenv("GITHUB_PAT", "fake")

    [loaded] = load_config(str(path))
    assert loaded.jit is False
    assert loaded.uses_jit_config is False


@pytest.mark.parametrize(
    "settings",
    [
        {"jit": "yes"},
        {"provider": "gitea", "base_url": "https://gitea.example"},
        {
            "main_workflow": ".github/workflows/main.yml",
            "main_runner_group_id": 2,
            "main_actions_policy_id": 3,
            "network_mode": "bridge",
            "runner_labels": "main-trusted",
        },
    ],
)
def test_rejects_invalid_jit_config(pool: PoolConfig, settings: dict[str, Any]) -> None:
    errors = validation_errors([replace(pool, **{"jit": True, **settings})])
    assert any("jit" in error for error in errors)


def test_warns_when_a_pat_runner_shares_a_host_with_jit_pools(
    pool: PoolConfig, org_pool: PoolConfig
) -> None:
    warnings = validation_warnings([replace(pool, jit=True), org_pool])
    assert any("org-pool" in w and "GITHUB_PAT" in w for w in warnings)
    assert not any("GITHUB_PAT" in w for w in validation_warnings([pool, org_pool]))


def test_jit_cannot_be_switched_off_by_a_dashboard_override(
    pool: PoolConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    jit_pool = replace(pool, jit=True)
    with closing(Store(":memory:")) as store:
        store.set_pool_override(jit_pool.name, {"jit": "false", "max_runners": 2})
        [effective] = ConfigResolver([jit_pool], 0, 0, store).resolve().pools

    assert effective.jit is True
    assert effective.max_runners == 2


def test_api_created_pool_gets_jit_on_a_jit_host(
    pool: PoolConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GITHUB_PAT", "fake")
    with closing(Store(":memory:")) as store:
        store.set_pool_override("ui-pool", {"owner": "test-org", "repo": "ci"}, origin="ui")
        jit_host = ConfigResolver([replace(pool, jit=True)], 0, 0, store).resolve().pools
        pat_host = ConfigResolver([pool], 0, 0, store).resolve().pools

    assert {p.name: p.jit for p in jit_host} == {pool.name: True, "ui-pool": True}
    assert {p.name: p.jit for p in pat_host} == {pool.name: False, "ui-pool": False}

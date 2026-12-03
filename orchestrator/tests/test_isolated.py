# Copyright (c) 2026 Mechemsi. All rights reserved.
# Licensed under the MIT License. See LICENSE file in the project root.

import json
import urllib.request
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from rorch.config import PoolConfig, fixed_fields, load_config, validation_errors
from rorch.docker_client import JOB_STARTED_HOOK_PATH, DockerClient
from rorch.github_client import GitHubClient
from rorch.resolver import ConfigResolver
from rorch.store import Store

HOOK = "/opt/rorch-hooks/deploy.sh"


@pytest.fixture
def isolated(pool: PoolConfig) -> PoolConfig:
    return replace(
        pool,
        name="deploy-app",
        isolated=True,
        runner_labels="self-hosted,linux,app-deploy",
        network_mode="bridge",
        job_started_hook=HOOK,
    )


def test_loads_isolated_pool(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "config.yml"
    path.write_text(f"""
pools:
  - name: deploy-app
    owner: test-owner
    repo: app
    isolated: true
    runner_labels: self-hosted,linux,app-deploy
    network_mode: bridge
    job_started_hook: {HOOK}
""")
    monkeypatch.setenv("GITHUB_PAT", "fake")

    [loaded] = load_config(str(path))
    assert loaded.isolated is True
    assert validation_errors([loaded]) == []


def test_isolated_and_ordinary_pools_cannot_share_a_host(
    isolated: PoolConfig, pool: PoolConfig
) -> None:
    assert any("dedicated host" in e for e in validation_errors([isolated, pool]))


@pytest.mark.parametrize(
    "settings",
    [
        {"repo": ""},
        {"job_started_hook": ""},
        {"network_mode": "host"},
        {"provider": "gitea", "base_url": "https://gitea.example"},
        {"isolated": "yes"},
        {"main_workflow": ".github/workflows/main.yml"},
    ],
)
def test_rejects_invalid_isolated_config(isolated: PoolConfig, settings: dict[str, Any]) -> None:
    assert validation_errors([replace(isolated, **settings)])


def test_isolated_runner_gets_no_socket_cache_or_pat(
    isolated: PoolConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    jit = Mock(return_value="jit-fixture")
    client = DockerClient(isolated_jit_config=jit)
    launch = Mock(return_value=0)
    monkeypatch.setattr(client, "ensure_image", Mock(return_value=True))
    monkeypatch.setattr(client, "_exec", launch)

    assert client.spawn_runner(isolated)
    args = launch.call_args.args[0]
    joined = " ".join(args)
    assert "docker.sock" not in joined
    assert "/opt/runner-cache" not in joined
    assert "/opt/hostedtoolcache:" not in joined
    assert "-v" not in args
    assert "--privileged" not in args
    assert not any(arg.startswith("GITHUB_PAT=") for arg in args)
    assert isolated.pat not in joined
    assert "RORCH_JIT_CONFIG=jit-fixture" in args
    assert "RORCH_NO_DOCKER=1" in args
    assert args[args.index("--network") + 1] == "bridge"
    assert f"type=bind,src={HOOK},dst={JOB_STARTED_HOOK_PATH},readonly" in args
    jit.assert_called_once()


def test_missing_jit_config_prevents_isolated_launch(
    isolated: PoolConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = DockerClient(isolated_jit_config=Mock(return_value=None))
    launch = Mock(return_value=0)
    monkeypatch.setattr(client, "ensure_image", Mock(return_value=True))
    monkeypatch.setattr(client, "_exec", launch)

    assert not client.spawn_runner(isolated)
    launch.assert_not_called()


def test_isolated_jit_registration_sends_every_label(
    isolated: PoolConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[urllib.request.Request] = []

    @contextmanager
    def urlopen(request: urllib.request.Request, *, timeout: int) -> Iterator[SimpleNamespace]:
        calls.append(request)
        body = json.dumps({"encoded_jit_config": "jit-fixture"}).encode()
        yield SimpleNamespace(headers={}, status=201, read=lambda: body)

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)

    assert GitHubClient().create_isolated_jit_config(isolated, "runner") == "jit-fixture"
    [request] = calls
    assert request.full_url == (
        "https://api.github.com/repos/test-org/test-repo/actions/runners/generate-jitconfig"
    )
    assert request.get_method() == "POST"
    assert json.loads(request.data or b"") == {
        "name": "runner",
        "runner_group_id": 1,
        "labels": ["app-deploy", "linux", "self-hosted", "x64"],
        "work_folder": "_work",
    }


def test_isolated_host_ignores_unsafe_overlays(
    isolated: PoolConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GITHUB_PAT", "fake")
    with closing(Store(":memory:")) as store:
        store.set_pool_override("ui-pool", {"owner": "test-org", "repo": "pr-ci"}, origin="ui")
        store.set_pool_override(
            isolated.name,
            {"network_mode": "host", "runner_labels": "docker", "runner_image": "evil:1"},
        )

        effective = ConfigResolver([isolated], 0, 0, store).resolve()

    assert effective.pools == [isolated]
    assert fixed_fields(isolated) >= {"runner_labels", "network_mode", "runner_image"}


@pytest.fixture
def isolated_ci(isolated: PoolConfig) -> PoolConfig:
    return replace(
        isolated,
        name="ci-app",
        runner_labels="self-hosted,linux,app-ci",
        job_docker="sysbox",
        docker_mirror="http://10.210.0.1:5000",
    )


def test_loads_isolated_pool_with_job_docker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "config.yml"
    path.write_text(f"""
pools:
  - name: ci-app
    owner: test-owner
    repo: app
    isolated: true
    job_docker: sysbox
    docker_mirror: http://10.210.0.1:5000/
    runner_labels: self-hosted,linux,app-ci
    network_mode: bridge
    job_started_hook: {HOOK}
""")
    monkeypatch.setenv("GITHUB_PAT", "fake")

    [loaded] = load_config(str(path))
    assert (loaded.job_docker, loaded.docker_mirror) == ("sysbox", "http://10.210.0.1:5000")
    assert validation_errors([loaded]) == []


@pytest.mark.parametrize(
    "settings",
    [
        {"job_docker": "privileged"},
        {"job_docker": "dind"},
        {"isolated": False},
        {"docker_mirror": "http://10.210.0.1:5000/v2/x"},
        {"docker_mirror": "10.210.0.1:5000"},
        {"docker_mirror": "http://mirror:5000 --insecure"},
        {"job_docker": "", "docker_mirror": "http://10.210.0.1:5000"},
    ],
)
def test_rejects_invalid_job_docker(isolated_ci: PoolConfig, settings: dict[str, Any]) -> None:
    assert validation_errors([replace(isolated_ci, **settings)])


def test_job_docker_on_an_ordinary_pool_is_refused(pool: PoolConfig) -> None:
    errors = validation_errors([replace(pool, job_docker="sysbox")])
    assert any("isolated: true" in e for e in errors)


def test_isolated_runner_with_job_docker_gets_its_own_daemon(
    isolated_ci: PoolConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = DockerClient(isolated_jit_config=Mock(return_value="jit-fixture"))
    launch = Mock(return_value=0)
    monkeypatch.setattr(client, "ensure_image", Mock(return_value=True))
    monkeypatch.setattr(client, "_exec", launch)

    assert client.spawn_runner(isolated_ci)
    args = launch.call_args.args[0]
    joined = " ".join(args)
    # Its own daemon under the user-namespaced runtime: no host socket, cache, PAT or privilege.
    assert args[args.index("--runtime") + 1] == "sysbox-runc"
    assert args[args.index("--entrypoint") + 1] == "/isolated-docker-entrypoint.sh"
    assert "--privileged" not in args
    assert "docker.sock" not in joined
    assert "/opt/runner-cache" not in joined
    assert "/opt/hostedtoolcache:" not in joined
    assert "-v" not in args
    assert not any(arg.startswith("GITHUB_PAT=") for arg in args)
    assert isolated_ci.pat not in joined
    assert "RORCH_NO_DOCKER=1" not in args
    assert "RORCH_JIT_CONFIG=jit-fixture" in args
    assert "RORCH_DOCKER_MIRROR=http://10.210.0.1:5000" in args
    assert args[args.index("--network") + 1] == "bridge"
    assert args[args.index("--pids-limit") + 1] == "8192"
    # Every option comes before the image, which is last.
    assert args.index("--runtime") < len(args) - 1


def test_isolated_runner_without_job_docker_keeps_no_docker(
    isolated: PoolConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = DockerClient(isolated_jit_config=Mock(return_value="jit-fixture"))
    launch = Mock(return_value=0)
    monkeypatch.setattr(client, "ensure_image", Mock(return_value=True))
    monkeypatch.setattr(client, "_exec", launch)

    assert client.spawn_runner(isolated)
    args = launch.call_args.args[0]
    assert "--runtime" not in args
    assert "RORCH_NO_DOCKER=1" in args
    assert args[args.index("--pids-limit") + 1] == "512"


def test_job_docker_cannot_be_overridden_from_the_dashboard(isolated_ci: PoolConfig) -> None:
    assert fixed_fields(isolated_ci) >= {"job_docker", "docker_mirror"}

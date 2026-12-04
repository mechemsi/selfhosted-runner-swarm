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

from rorch import docker_client as docker_client_module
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


# ── docker_proxy pools ─────────────────────────────────────────────────────


@pytest.fixture
def proxied(pool: PoolConfig) -> PoolConfig:
    return replace(pool, name="ci", docker_proxy=True, memory_limit="4g")


def _proxied_client(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, jit: Mock
) -> tuple[DockerClient, Mock, Mock]:
    import socket

    from rorch import docker_client

    monkeypatch.setattr(docker_client, "PROXY_DIR", str(tmp_path))
    client = DockerClient(isolated_jit_config=jit)
    launch = Mock(return_value=0)
    capture = Mock(return_value=("", 0))
    monkeypatch.setattr(client, "ensure_image", Mock(return_value=True))
    monkeypatch.setattr(client, "_exec", launch)
    monkeypatch.setattr(client, "_capture", capture)
    real_mkdir = Path.mkdir

    def mkdir_and_listen(self: Path, *args: Any, **kwargs: Any) -> None:
        real_mkdir(self, *args, **kwargs)
        listener = socket.socket(socket.AF_UNIX)
        listener.bind(str(self / "docker.sock"))
        listener.close()

    monkeypatch.setattr(Path, "mkdir", mkdir_and_listen)
    return client, launch, capture


def test_proxied_runner_gets_its_own_socket_a_work_volume_and_no_pat(
    proxied: PoolConfig, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    jit = Mock(return_value="jit-fixture")
    client, launch, capture = _proxied_client(monkeypatch, tmp_path, jit)
    digest = "sha256:" + "e" * 64
    monkeypatch.setattr(docker_client_module, "resolve_digest", Mock(return_value=digest))

    assert client.spawn_runner(proxied)
    args = launch.call_args.args[0]
    name = args[args.index("--name") + 1]
    joined = " ".join(args)
    assert "/var/run/docker.sock:/var/run/docker.sock" not in joined
    assert f"type=bind,src={tmp_path}/{name}/docker.sock,dst=/var/run/docker.sock" in args
    assert f"type=volume,src=rorch-work-{name},dst=/home/runner/actions-runner/_work" in args
    assert "--tmpfs" not in args
    assert "RORCH_JIT_CONFIG=jit-fixture" in args
    assert proxied.pat not in joined
    assert not any(arg.startswith("GITHUB_PAT=") for arg in args)
    image = args[-1]
    assert image.endswith(f"@{digest}")
    cache = f"/opt/runner-cache/{proxied.container_prefix}/toolcache:/opt/hostedtoolcache"
    assert cache in args
    assert "/opt/hostedtoolcache:/opt/hostedtoolcache" not in args
    volume = capture.call_args.args[0]
    assert volume[:4] == ["volume", "create", "--label", f"rorch.owner={name}"]
    assert "o=size=2048m,uid=1000,gid=1000" in volume


def test_proxied_runner_does_not_start_without_the_proxy(
    proxied: PoolConfig, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from rorch import docker_client

    monkeypatch.setattr(docker_client, "PROXY_DIR", str(tmp_path))
    monkeypatch.setattr(docker_client, "PROXY_SOCKET_WAIT", 0)
    client = DockerClient(isolated_jit_config=Mock(return_value="jit"))
    launch = Mock(return_value=0)
    monkeypatch.setattr(client, "ensure_image", Mock(return_value=True))
    monkeypatch.setattr(client, "_exec", launch)

    assert not client.spawn_runner(proxied)
    launch.assert_not_called()


@pytest.mark.parametrize(
    "settings",
    [
        {"isolated": True},
        {"docker_proxy": "yes"},
        {"runner_image": "gh-runner:2.338.2"},
        {"runner_image": "rorch-runner-local"},
    ],
)
def test_rejects_invalid_docker_proxy_config(proxied: PoolConfig, settings: dict[str, Any]) -> None:
    assert validation_errors([replace(proxied, **settings)])


def test_proxied_pools_accept_registry_and_digest_images(proxied: PoolConfig) -> None:
    for image in ("ghcr.io/mechemsi/rorch-runner:{version}", "x@sha256:" + "a" * 64):
        assert not validation_errors([replace(proxied, runner_image=image)])


def test_loads_docker_proxy_from_defaults(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "config.yml"
    path.write_text("""
defaults:
  docker_proxy: true
pools:
  - name: ci
    owner: test-owner
    repo: app
""")
    monkeypatch.setenv("GITHUB_PAT", "fake")
    [loaded] = load_config(str(path))
    assert loaded.docker_proxy is True
    assert validation_errors([loaded]) == []


def test_proxied_runner_does_not_start_from_an_unpinned_tag(
    proxied: PoolConfig, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    client, launch, _ = _proxied_client(monkeypatch, tmp_path, Mock(return_value="jit"))
    monkeypatch.setattr(docker_client_module, "resolve_digest", Mock(return_value=None))

    assert not client.spawn_runner(proxied)
    launch.assert_not_called()


def test_pinned_digest_survives_a_registry_outage(monkeypatch: pytest.MonkeyPatch) -> None:
    client = DockerClient()
    resolve = Mock(side_effect=["sha256:" + "1" * 64, None])
    monkeypatch.setattr(docker_client_module, "resolve_digest", resolve)
    monkeypatch.setattr(docker_client_module, "DIGEST_TTL", 0)
    first = client._pinned("ghcr.io/o/r:1")
    assert first == "ghcr.io/o/r:1@sha256:" + "1" * 64
    assert client._pinned("ghcr.io/o/r:1") == first

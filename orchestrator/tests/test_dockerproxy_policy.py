# Copyright (c) 2026 Mechemsi. All rights reserved.
# Licensed under the MIT License. See LICENSE file in the project root.

import asyncio
import json
from typing import Any
from urllib.parse import parse_qsl, urlencode

import pytest

from rorch.dockerproxy.policy import (
    OWNER_LABEL,
    WORK_DIR,
    Decision,
    Policy,
    RefusedError,
    Request,
    Runner,
    check_path,
    split_version,
)

ME = "gh-runner-pve3-ci-aaaa1111"
OTHER = "gh-runner-pve3-deploy-petopolis-bbbb2222"
SOCKET = f"/run/rorch-docker/{ME}/docker.sock"
RUNNER = Runner(
    name=ME,
    socket_host_path=SOCKET,
    work_volume=f"rorch-work-{ME}",
    image="sha256:" + "1" * 64,
    host_binds=frozenset(
        {
            ("/opt/hostedtoolcache", "/opt/runner-cache/ci/toolcache"),
            ("/home/runner/.npm", "/opt/runner-cache/ci/npm"),
        }
    ),
)
MINE_ID = "a" * 64
THEIRS_ID = "b" * 64
EXEC_MINE = "c" * 64
EXEC_THEIRS = "d" * 64
NS = f"rorch-job/{ME}"
MY_IMAGE = "e" * 64
RUNNER_IMAGE_ID = "f" * 64
SHARED_IMAGE = "9" * 64
IMAGES: dict[str, dict[str, Any]] = {
    MY_IMAGE: {"Id": f"sha256:{MY_IMAGE}", "RepoTags": [f"{NS}/app:1"], "RepoDigests": []},
    RUNNER_IMAGE_ID: {
        "Id": f"sha256:{RUNNER_IMAGE_ID}",
        "RepoTags": ["ghcr.io/mechemsi/rorch-runner:1.7.0"],
        "RepoDigests": ["ghcr.io/mechemsi/rorch-runner@sha256:" + "8" * 64],
        "Config": {"Labels": {"rorch.keep": "true"}},
    },
    SHARED_IMAGE: {
        "Id": f"sha256:{SHARED_IMAGE}",
        "RepoTags": [f"{NS}/mixed:1", "node:22"],
        "RepoDigests": [],
    },
}
IMAGE_REFS = {
    f"{NS}/app:1": MY_IMAGE,
    f"docker.io/{NS}/app:1": MY_IMAGE,
    "sha256:" + MY_IMAGE: MY_IMAGE,
    "ghcr.io/mechemsi/rorch-runner:1.7.0": RUNNER_IMAGE_ID,
    RUNNER_IMAGE_ID[:12]: RUNNER_IMAGE_ID,
    "sha256:" + RUNNER_IMAGE_ID: RUNNER_IMAGE_ID,
    "ghcr.io/mechemsi/rorch-runner@sha256:" + "8" * 64: RUNNER_IMAGE_ID,
    f"{NS}/mixed:1": SHARED_IMAGE,
    "node:22": SHARED_IMAGE,
}


class FakeDaemon:
    def __init__(self) -> None:
        self.objects: dict[tuple[str, str], dict[str, Any]] = {
            ("containers", "mine"): {"Id": MINE_ID, "Config": {"Labels": {OWNER_LABEL: ME}}},
            ("containers", MINE_ID): {"Id": MINE_ID, "Config": {"Labels": {OWNER_LABEL: ME}}},
            ("containers", OTHER): {"Id": THEIRS_ID, "Config": {"Labels": {}}},
            ("containers", THEIRS_ID): {"Id": THEIRS_ID, "Config": {"Labels": {}}},
            ("containers", "theirs"): {
                "Id": THEIRS_ID,
                "Config": {"Labels": {OWNER_LABEL: "gh-runner-x"}},
            },
            ("exec", EXEC_MINE): {"ContainerID": MINE_ID},
            ("exec", EXEC_THEIRS): {"ContainerID": THEIRS_ID},
            ("networks", "mynet"): {"Id": "n" * 64, "Labels": {OWNER_LABEL: ME}},
            ("networks", "theirnet"): {"Id": "m" * 64, "Labels": {}},
            ("volumes", "myvol"): {"Name": "myvol", "Labels": {OWNER_LABEL: ME}},
            ("volumes", f"rorch-work-{ME}"): {"Name": "w", "Labels": {OWNER_LABEL: ME}},
            ("volumes", "theirvol"): {"Name": "theirvol", "Labels": None},
        }
        self.created: list[str] = []

    async def inspect(self, kind: str, ref: str) -> dict[str, Any] | None:
        return self.objects.get((kind, ref))

    async def image(self, ref: str) -> dict[str, Any] | None:
        image_id = IMAGE_REFS.get(ref)
        return IMAGES[image_id] if image_id else None

    async def info(self) -> dict[str, Any]:
        return {
            "ServerVersion": "29.9.3",
            "Containers": 40,
            "Images": 300,
            "Name": "host",
            "SystemTime": "2026-12-04T09:41:45.75Z",
        }

    async def create_volume(self, name: str, labels: dict[str, str]) -> bool:
        self.created.append(name)
        self.objects[("volumes", name)] = {"Name": name, "Labels": labels}
        return True


def decide(method: str, path: str, body: Any = None, query: str = "") -> Decision:
    raw = json.dumps(body).encode() if body is not None else None
    return asyncio.run(Policy(RUNNER, FakeDaemon()).decide(Request(method, path, query, raw)))


def refused(method: str, path: str, body: Any = None, query: str = "") -> RefusedError:
    with pytest.raises(RefusedError) as caught:
        decide(method, path, body, query)
    return caught.value


def create(host: dict[str, Any], **extra: Any) -> dict[str, Any]:
    decision = decide("POST", "/containers/create", {"Image": "x", "HostConfig": host, **extra})
    assert decision.body is not None
    return json.loads(decision.body)


# ── escapes the proxy must refuse ────────────────────────────────────────────


@pytest.mark.parametrize(
    "host",
    [
        {"Privileged": True},
        {"CapAdd": ["SYS_ADMIN"]},
        {"CapAdd": ["ALL"]},
        {"CapAdd": ["CAP_NET_ADMIN"]},
        {"NetworkMode": "host"},
        {"PidMode": "host"},
        {"IpcMode": "host"},
        {"UTSMode": "host"},
        {"UsernsMode": "host"},
        {"CgroupnsMode": "host"},
        {"Devices": [{"PathOnHost": "/dev/sda", "PathInContainer": "/dev/sda"}]},
        {"DeviceRequests": [{"Driver": "nvidia", "Count": -1}]},
        {"DeviceCgroupRules": ["a *:* rwm"]},
        {"SecurityOpt": ["seccomp=unconfined"]},
        {"SecurityOpt": ["apparmor=unconfined"]},
        {"SecurityOpt": ["label=disable"]},
        {"SecurityOpt": ["systempaths=unconfined"]},
        {"MaskedPaths": []},
        {"ReadonlyPaths": []},
        {"CgroupParent": "/"},
        {"Runtime": "io.containerd.runsc.v1"},
        {"VolumeDriver": "local-persist"},
        {"OomScoreAdj": -1000},
        {"LogConfig": {"Type": "syslog", "Config": {}}},
        {"Binds": ["/:/host"]},
        {"Binds": ["/etc:/etc2:ro"]},
        {"Binds": ["/opt/gh-runner:/x"]},
        {"Binds": ["/root:/x"]},
        {"Binds": ["/var/lib/docker:/x"]},
        {"Binds": ["/opt/hostedtoolcache/../gh-runner:/x"]},
        {"Binds": ["/opt/hostedtoolcache/node:/x"]},
        {"Binds": ["/opt/runner-cache/ci/toolcache:/x"]},
        {"Binds": [f"/run/rorch-docker/{OTHER}/docker.sock:/var/run/docker.sock"]},
        {"Binds": ["/home/runner/actions-runner/_work:/w:rshared"]},
        {"Binds": ["theirvol:/data"]},
        {"Mounts": [{"Type": "bind", "Source": "/", "Target": "/host"}]},
        {"Mounts": [{"Type": "bind", "Source": "/opt/gh-runner/.env", "Target": "/e"}]},
        {"Mounts": [{"Type": "volume", "Source": "theirvol", "Target": "/v"}]},
        {
            "Mounts": [
                {
                    "Type": "volume",
                    "Source": "newvol",
                    "Target": "/v",
                    "VolumeOptions": {
                        "DriverConfig": {"Name": "local", "Options": {"o": "bind", "device": "/"}}
                    },
                }
            ]
        },
        {"Mounts": [{"Type": "npipe", "Source": "x", "Target": "/x"}]},
        {"NetworkMode": f"container:{OTHER}"},
        {"PidMode": "container:theirs"},
        {"NetworkMode": "theirnet"},
        {"VolumesFrom": [OTHER]},
        {"Links": ["theirs:db"]},
    ],
)
def test_refuses_host_level_container_options(host: dict[str, Any]) -> None:
    assert refused("POST", "/containers/create", {"Image": "x", "HostConfig": host}).status in (
        403,
        404,
    )


def test_refuses_endpoint_on_a_foreign_network() -> None:
    body = {"Image": "x", "NetworkingConfig": {"EndpointsConfig": {"theirnet": {}}}}
    assert refused("POST", "/containers/create", body).status == 403


@pytest.mark.parametrize("sub", ["json", "logs", "export", "stop", "kill", "archive", "attach"])
def test_refuses_calls_on_containers_it_did_not_create(sub: str) -> None:
    assert refused("GET", f"/containers/{OTHER}/{sub}").status == 403
    assert refused("POST", f"/containers/theirs/{sub}").status == 403


def test_refuses_exec_rm_and_commit_on_foreign_containers() -> None:
    assert refused("POST", f"/containers/{OTHER}/exec", {"Cmd": ["sh"]}).status == 403
    assert refused("DELETE", f"/containers/{OTHER}").status == 403
    assert refused("POST", "/commit", query=f"container={OTHER}").status == 403
    assert refused("POST", f"/exec/{EXEC_THEIRS}/start").status == 403
    assert refused("GET", f"/exec/{EXEC_THEIRS}/json").status == 403


def test_refuses_privileged_exec_even_in_its_own_container() -> None:
    assert refused("POST", "/containers/mine/exec", {"Cmd": ["sh"], "Privileged": True})


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("POST", "/plugins/pull"),
        ("GET", "/plugins"),
        ("POST", "/swarm/init"),
        ("GET", "/nodes"),
        ("POST", "/services/create"),
        ("GET", "/secrets"),
        ("POST", "/configs/create"),
        ("PUT", "/volumes/theirvol"),
        ("GET", "/networks/theirnet"),
        ("DELETE", "/volumes/theirvol"),
        ("POST", "/containers/mine/bogus"),
        ("DELETE", "/containers/mine/exec"),
    ],
)
def test_refuses_daemon_wide_and_unknown_calls(method: str, path: str) -> None:
    assert refused(method, path).status in (403, 404)


@pytest.mark.parametrize(
    "body",
    [
        {"Name": "n", "Driver": "macvlan", "Options": {"parent": "eth0"}},
        {"Name": "n", "Options": {"com.docker.network.bridge.name": "docker0"}},
        {"Name": "n", "IPAM": {"Config": [{"Subnet": "192.168.1.0/24"}]}},
        {"Name": "n", "ConfigFrom": {"Network": "x"}},
        {"Name": "n", "Scope": "swarm"},
    ],
)
def test_refuses_networks_that_reach_the_host(body: dict[str, Any]) -> None:
    assert refused("POST", "/networks/create", body).status == 403


@pytest.mark.parametrize(
    "body",
    [
        {"Name": "v", "DriverOpts": {"type": "none", "o": "bind", "device": "/"}},
        {"Name": "v", "DriverOpts": {"type": "tmpfs", "device": "tmpfs", "o": "bind"}},
        {"Name": "v", "Driver": "local-persist"},
        {"Name": "theirvol"},
    ],
)
def test_refuses_volumes_that_reach_the_host_or_another_job(body: dict[str, Any]) -> None:
    assert refused("POST", "/volumes/create", body).status == 403


def test_refuses_host_network_builds() -> None:
    assert refused("POST", "/build", query="networkmode=host&t=x").status == 403


@pytest.mark.parametrize(
    "path", ["/containers/../plugins", "/containers//x", "/images/%2e%2e/json", "/a/./b"]
)
def test_refuses_paths_a_router_could_read_differently(path: str) -> None:
    with pytest.raises(RefusedError):
        check_path(path)


# ── what normal CI needs ─────────────────────────────────────────────────────


def test_stamps_the_owner_on_create() -> None:
    body = create({}, Labels={OWNER_LABEL: "someone-else", "app": "x"})
    assert body["Labels"] == {OWNER_LABEL: ME, "app": "x"}


def test_maps_the_runner_paths_github_mounts_into_container_jobs() -> None:
    work = f"{WORK_DIR}/repo/repo"
    body = create(
        {
            "Binds": [
                "/var/run/docker.sock:/var/run/docker.sock",
                f"{work}:/__w/repo/repo",
                f"{WORK_DIR}/_temp:/__w/_temp",
                "/home/runner/actions-runner/externals:/__e:ro",
                "/opt/hostedtoolcache:/__t",
                "cachevol:/cache",
            ]
        }
    )
    host = body["HostConfig"]
    assert host["Binds"] == [
        f"{SOCKET}:/var/run/docker.sock",
        "/opt/runner-cache/ci/toolcache:/__t",
        "cachevol:/cache",
    ]
    work_mount, temp_mount, externals = host["Mounts"]
    assert work_mount == {
        "Type": "volume",
        "Source": f"rorch-work-{ME}",
        "Target": "/__w/repo/repo",
        "ReadOnly": False,
        "VolumeOptions": {"NoCopy": True, "Subpath": "repo/repo"},
    }
    assert temp_mount["VolumeOptions"]["Subpath"] == "_temp"
    assert externals == {
        "Type": "image",
        "Source": RUNNER.image,
        "Target": "/__e",
        "ReadOnly": True,
        "ImageOptions": {"Subpath": "home/runner/actions-runner/externals"},
    }


def test_creates_a_missing_named_volume_as_its_own() -> None:
    daemon = FakeDaemon()
    request = Request(
        "POST", "/containers/create", "", json.dumps({"HostConfig": {"Binds": ["new:/d"]}}).encode()
    )
    asyncio.run(Policy(RUNNER, daemon).decide(request))
    assert daemon.created == ["new"]
    assert daemon.objects[("volumes", "new")]["Labels"] == {OWNER_LABEL: ME}


def test_allows_default_caps_tmpfs_own_networks_and_compose_options() -> None:
    body = create(
        {
            "CapAdd": ["NET_BIND_SERVICE", "CAP_CHOWN"],
            "NetworkMode": "mynet",
            "SecurityOpt": ["no-new-privileges:true"],
            "Tmpfs": {"/run": "size=64m"},
            "PortBindings": {"5432/tcp": [{"HostPort": ""}]},
            "Mounts": [{"Type": "tmpfs", "Target": "/tmp"}, {"Type": "volume", "Target": "/anon"}],
            "IpcMode": "shareable",
        },
        NetworkingConfig={"EndpointsConfig": {"mynet": {"Aliases": ["db"]}}},
    )
    assert body["HostConfig"]["NetworkMode"] == "mynet"


def test_rewrites_owned_calls_to_the_full_id() -> None:
    assert decide("POST", "/containers/mine/start").path == f"/containers/{MINE_ID}/start"
    assert decide("GET", "/containers/mine/attach/ws").path == f"/containers/{MINE_ID}/attach/ws"
    assert decide("DELETE", "/containers/mine").path == f"/containers/{MINE_ID}"
    assert decide("POST", "/networks/mynet/connect", {"Container": "mine"}).path == (
        "/networks/" + "n" * 64 + "/connect"
    )
    commit = decide("POST", "/commit", query=f"container=mine&repo={NS}/x")
    assert ("container", MINE_ID) in parse_qsl(commit.query or "")
    assert decide("POST", f"/exec/{EXEC_MINE}/start").path is None


def test_adds_the_owner_filter_to_lists_and_prunes() -> None:
    query = decide("GET", "/containers/json", query='all=1&filters={"label":["x=1"]}').query
    filters = json.loads(dict(parse_qsl(query or ""))["filters"])
    assert filters["label"] == ["x=1", f"{OWNER_LABEL}={ME}"]
    legacy = decide("POST", "/volumes/prune", query='filters={"label":{"a":true}}').query
    assert json.loads(dict(parse_qsl(legacy or ""))["filters"])["label"] == [
        "a",
        f"{OWNER_LABEL}={ME}",
    ]
    assert decide("GET", "/networks").query


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/_ping"),
        ("HEAD", "/_ping"),
        ("GET", "/version"),
        ("GET", "/images/ghcr.io/mechemsi/x:1/json"),
        ("POST", "/build"),
        ("POST", "/grpc"),
        ("POST", "/session"),
    ],
)
def test_passes_shared_calls(method: str, path: str) -> None:
    assert decide(method, path).path is None


def test_registry_login_and_pulls_only_reach_public_registries() -> None:
    assert decide("POST", "/auth", {"serveraddress": "ghcr.io", "username": "u"}).path is None
    assert refused("POST", "/auth", {"serveraddress": "192.168.1.184:3000"}).status == 403
    assert refused("POST", "/images/create", query="fromImage=192.168.1.97:8006/x").status == 403
    assert refused("POST", "/images/registry.lan/x/push").status == 403


def test_allows_tmpfs_volumes_and_own_names() -> None:
    body = {
        "Name": "v",
        "DriverOpts": {"type": "tmpfs", "device": "tmpfs", "o": "size=1g,uid=1000"},
    }
    created = json.loads(decide("POST", "/volumes/create", body).body or b"")
    assert created["Labels"] == {OWNER_LABEL: ME}


def test_split_version() -> None:
    assert split_version("/v1.47/containers/json") == ("/v1.47", "/containers/json")
    assert split_version("/_ping") == ("", "/_ping")


# ── review findings 2026-12-04 ─────────────────────────────────────────────


@pytest.mark.parametrize(
    ("method", "path", "query"),
    [
        ("POST", "/images/node:22/tag", "repo=ghcr.io/mechemsi/rorch-runner&tag=1.7.0"),
        ("POST", f"/images/{NS}/app:1/tag", "repo=node&tag=22"),
        ("DELETE", "/images/ghcr.io/mechemsi/rorch-runner:1.7.0", ""),
        ("POST", "/build", "t=ghcr.io/mechemsi/rorch-runner:1.7.0"),
        ("POST", "/build", "t=cfieds-ci:abc"),
        ("POST", "/images/create", "fromSrc=-&repo=ghcr.io/mechemsi/rorch-runner&tag=1.7.0"),
        ("POST", "/commit", "container=mine&repo=node&tag=22"),
        ("POST", "/images/load", ""),
    ],
)
def test_finding1_writes_only_into_the_runners_namespace(
    method: str, path: str, query: str
) -> None:
    assert refused(method, path, query=query).status == 403


def test_finding1_prune_keeps_the_runner_image() -> None:
    query = decide("POST", "/images/prune", query='filters={"dangling":["false"]}').query
    filters = json.loads(dict(parse_qsl(query or ""))["filters"])
    assert filters == {"dangling": ["false"], "label!": ["rorch.keep=true"]}


@pytest.mark.parametrize(
    "query",
    [
        "networkmode=host",
        "networkmode=container:" + "b" * 64,
        "networkmode=theirnet",
        "version=1",
        "isolation=hyperv",
        "cgroupparent=/",
        "remote=http://192.168.1.97:8006/",
        "securityopt=seccomp=unconfined",
    ],
)
def test_finding2_build_options_are_allow_listed(query: str) -> None:
    assert refused("POST", "/build", query=query).status == 403


def test_finding2_normal_builds_pass() -> None:
    query = f"t={NS}/ci:abc&networkmode=default&version=2&buildargs={{}}&extrahosts=a:1.2.3.4"
    assert decide("POST", "/build", query=query).path is None


def test_finding3_system_df_is_refused_and_info_trimmed() -> None:
    assert refused("GET", "/system/df").status == 403
    reply = decide("GET", "/info").reply
    assert reply == {
        "ServerVersion": "29.9.3",
        "Name": "host",
        "SystemTime": "2026-12-04T09:41:45.75Z",
        "Swarm": {"LocalNodeState": "inactive"},
    }


@pytest.mark.parametrize(
    "query",
    [
        "fromSrc=http://192.168.1.97:8006/x.tar",
        "fromSrc=-&evil=1",
        "fromImage=x&fromSrc=file:///etc",
    ],
)
def test_finding4_no_url_imports(query: str) -> None:
    assert refused("POST", "/images/create", query=query).status == 403


def test_finding4_pull_and_stdin_import_pass() -> None:
    assert decide("POST", "/images/create", query="fromImage=postgres&tag=16").path is None
    assert decide("POST", "/images/create", query=f"fromSrc=-&repo={NS}/i&tag=1").path is None


# ── second review round 2026-12-04: namespace, not a denylist ───────────────


@pytest.mark.parametrize(
    "name",
    [
        "index.docker.io/ghcr.io/mechemsi/rorch-runner:1",
        "GHCR.IO/mechemsi/rorch-runner:1.7.0",
        "ghcr.io/MECHEMSI/rorch-runner:1.7.0",
        "ghcr.io/mechemsi/rorch-runnerx:1",
        "rorch-runner",
        "RORCH-JOB/" + ME + "/x",
        f"rorch-job/{ME}x/app",
        f"rorch-job/{ME}",
        f"evil.io/rorch-job/{ME}/app",
        f"localhost/rorch-job/{ME}/app",
    ],
)
def test_round2a_lookalike_names_are_not_the_namespace(name: str) -> None:
    repo, _, tag = (
        name.rpartition(":")
        if name.count(":") and "/" not in name.rpartition(":")[2]
        else (name, "", "")
    )
    assert refused("POST", f"/images/{NS}/app:1/tag", query=f"repo={repo}&tag={tag}").status == 403
    assert refused("POST", "/build", query=f"t={name}").status == 403


@pytest.mark.parametrize(
    "name", [f"{NS}/app:2", f"docker.io/{NS}/app", f"index.docker.io/{NS}/a/b:c"]
)
def test_round2a_names_in_the_namespace_are_writable(name: str) -> None:
    assert decide("POST", "/build", query=f"t={name}").path is None


@pytest.mark.parametrize(
    "outputs",
    [
        '[{"Type":"moby","Attrs":{"name":"ghcr.io/mechemsi/rorch-runner:1.7.0"}}]',
        f'[{{"Type":"moby","Attrs":{{"name":"{NS}/ok,node:22"}}}}]',
        '[{"Type":"image","Attrs":{"name":"node:22","push":"true"}}]',
        '[{"Type":"local","Attrs":{"dest":"/etc"}}]',
        '[{"Type":"tar","Attrs":{}}]',
        '[{"Type":"moby","Attrs":{},"Extra":1}]',
        "not json",
        '{"Type":"moby"}',
    ],
)
def test_round2b_build_outputs_are_checked(outputs: str) -> None:
    assert refused("POST", "/build", query=urlencode({"outputs": outputs})).status in (400, 403)


def test_round2b_default_and_own_outputs_pass() -> None:
    for outputs in [
        '[{"Type":"moby","Attrs":{}}]',
        f'[{{"Type":"moby","Attrs":{{"name":"{NS}/a"}}}}]',
    ]:
        assert decide("POST", "/build", query=urlencode({"outputs": outputs})).path is None


@pytest.mark.parametrize(
    "ref",
    [
        RUNNER_IMAGE_ID[:12],
        "sha256:" + RUNNER_IMAGE_ID,
        "ghcr.io/mechemsi/rorch-runner@sha256:" + "8" * 64,
        f"{NS}/mixed:1",
        "node:22",
    ],
)
def test_round2c_delete_and_tag_source_resolve_the_image(ref: str) -> None:
    assert refused("DELETE", f"/images/{ref}").status == 403
    assert refused("POST", f"/images/{ref}/tag", query=f"repo={NS}/copy").status == 403


def test_round2c_own_images_can_be_retagged_and_deleted() -> None:
    assert decide("DELETE", f"/images/{NS}/app:1").path is None
    assert decide("DELETE", f"/images/sha256:{MY_IMAGE}").path is None
    tag = decide("POST", f"/images/{NS}/app:1/tag", query=f"repo={NS}/app&tag=2")
    assert tag.path == f"/images/sha256:{MY_IMAGE}/tag"


@pytest.mark.parametrize(
    ("method", "path", "query", "body"),
    [
        ("GET", "/containers/json", "all=1&evil=1", None),
        ("POST", "/containers/mine/stop", "t=1&signal=KILL&x=1", None),
        ("POST", "/images/create", "fromImage=node&tag=22&x=1", None),
        ("POST", "/containers/create", "", {"Image": "x", "Unknown": 1}),
        ("POST", "/containers/create", "", {"Image": "x", "HostConfig": {"Unknown": 1}}),
        (
            "POST",
            "/containers/create",
            "",
            {"Image": "x", "HostConfig": {"Annotations": {"a": "b"}}},
        ),
        ("POST", "/containers/mine/exec", "", {"Cmd": ["sh"], "Unknown": 1}),
        ("POST", f"/exec/{EXEC_MINE}/start", "", {"Detach": False, "Unknown": 1}),
        ("POST", "/networks/create", "", {"Name": "n", "Unknown": 1}),
        ("POST", "/volumes/create", "", {"Name": "v", "Unknown": 1}),
        ("POST", "/networks/mynet/connect", "", {"Container": "mine", "Unknown": 1}),
        (
            "POST",
            "/containers/create",
            "",
            {"Image": "x", "HostConfig": {"Mounts": [{"Type": "tmpfs", "Target": "/t", "X": 1}]}},
        ),
    ],
)
def test_round2_unknown_query_keys_and_body_fields_are_refused(
    method: str, path: str, query: str, body: Any
) -> None:
    assert refused(method, path, body, query).status == 403


def test_round2_cli_zero_values_pass() -> None:
    body = create({"Privileged": False, "Devices": [], "DeviceRequests": None, "CgroupParent": ""})
    assert "HostConfig" in body


# ── third review round 2026-12-04: one reading of every key ─────────────────


@pytest.mark.parametrize(
    ("path", "query"),
    [
        (f"/images/{NS}/app:1/tag", f"repo=node&repo={NS}/x"),
        ("/build", f"t=node:22&t={NS}/x"),
        ("/images/create", "fromSrc=-&fromSrc=http://192.168.1.97/x&repo=" + NS + "/i"),
        ("/images/create", f"fromSrc=-&repo={NS}/i&fromImage=192.168.1.184:3000/x/y"),
        ("/images/create", "fromImage=node&fromSrc=http://192.168.1.97/x"),
    ],
)
def test_round3_repeated_or_conflicting_query_keys_are_refused(path: str, query: str) -> None:
    assert refused("POST", path, query=query).status in (400, 403)


def test_round3_forwards_a_canonical_query() -> None:
    decision = decide("POST", "/build", query=f"t={NS}/x&target=a;networkmode=host")
    assert decision.query == urlencode({"t": f"{NS}/x", "target": "a;networkmode=host"})


@pytest.mark.parametrize(
    "raw",
    [
        b'{"Image":"x","HostConfig":{"Privileged":false,"privileged":true}}',
        b'{"Image":"x","HostConfig":{},"HostConfig":{"Privileged":true}}',
        b'{"Image":"x","hostconfig":{"Privileged":true}}',
    ],
)
def test_round3_duplicate_and_case_colliding_json_keys_are_refused(raw: bytes) -> None:
    with pytest.raises(RefusedError):
        asyncio.run(
            Policy(RUNNER, FakeDaemon()).decide(Request("POST", "/containers/create", "", raw))
        )


def test_round3_forwards_a_canonical_body() -> None:
    raw = b'{"Name": "n",  "Driver": "bridge"}'
    decision = asyncio.run(
        Policy(RUNNER, FakeDaemon()).decide(Request("POST", "/networks/create", "", raw))
    )
    assert json.loads(decision.body or b"") == {
        "Name": "n",
        "Driver": "bridge",
        "Labels": {OWNER_LABEL: ME},
    }


@pytest.mark.parametrize(
    "server", ["localhost:5000", "registry", "registry:5000", "[::1]:5000", "10.0.0.5"]
)
def test_round3_registry_login_only_to_public_hosts(server: str) -> None:
    assert refused("POST", "/auth", {"serveraddress": server}).status == 403


@pytest.mark.parametrize(
    ("body"),
    [
        {"Name": "n", "IPAM": {"Driver": "default", "Evil": 1}},
        {"Name": "n", "IPAM": {"Config": [{"Subnet": "10.201.0.0/24", "Evil": 1}]}},
    ],
)
def test_round3_ipam_fields_are_allow_listed(body: dict[str, Any]) -> None:
    assert refused("POST", "/networks/create", body).status == 403


def test_round3_log_config_fields_are_allow_listed() -> None:
    host = {"LogConfig": {"Type": "json-file", "Config": {}, "Evil": 1}}
    assert refused("POST", "/containers/create", {"Image": "x", "HostConfig": host}).status == 403

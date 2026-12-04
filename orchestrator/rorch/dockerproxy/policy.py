# Copyright (c) 2026 Mechemsi. All rights reserved.
# Licensed under the MIT License. See LICENSE file in the project root.

"""What a runner may ask of the host Docker daemon.

Deny by default: a call not in ROUTES gets 403. The routes that are listed fall
into three groups:

- shared and harmless (ping, version, images, BuildKit): passed through;
- create calls (container, network, volume, exec): the body is checked for
  host-level options and stamped with OWNER_LABEL = the runner's name;
- calls on an existing object: allowed only if that object carries the
  caller's owner label. The path is rewritten to the full ID, so a rename
  between the check and the call cannot swap the target. List and prune
  calls get an owner label filter added.

Bind mounts are refused except the few paths the GitHub runner itself mounts
into `container:` jobs and Docker actions, each mapped to something the
runner owns: the host docker.sock becomes the runner's own proxy socket, its
work dir becomes a subpath of its work volume (the daemon resolves volume
subpaths without following symlinks out of the volume), its externals dir
becomes a read-only image mount of the runner image, and the host dirs the
runner container itself has (tool cache, pool caches) stay as they are.
"""

import json
import os
import posixpath
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from ipaddress import ip_network
from typing import Any, Protocol
from urllib.parse import parse_qsl, urlencode

OWNER_LABEL = "rorch.owner"
RUNNER_DIR = "/home/runner/actions-runner"
WORK_DIR = f"{RUNNER_DIR}/_work"
EXTERNALS_DIR = f"{RUNNER_DIR}/externals"
HOST_DOCKER_SOCKETS = frozenset({"/var/run/docker.sock", "/run/docker.sock"})

# Docker's default capability set: adding one of these changes nothing.
DEFAULT_CAPS = frozenset(
    {
        "AUDIT_WRITE",
        "CHOWN",
        "DAC_OVERRIDE",
        "FOWNER",
        "FSETID",
        "KILL",
        "MKNOD",
        "NET_BIND_SERVICE",
        "NET_RAW",
        "SETFCAP",
        "SETGID",
        "SETPCAP",
        "SETUID",
        "SYS_CHROOT",
    }
)
ALLOWED_SECURITY_OPTS = frozenset({"no-new-privileges", "no-new-privileges:true"})
ALLOWED_LOG_DRIVERS = frozenset({"", "json-file", "local", "journald", "none"})
ALLOWED_NETWORK_OPTIONS = frozenset(
    {
        "com.docker.network.driver.mtu",
        "com.docker.network.bridge.enable_icc",
        "com.docker.network.bridge.enable_ip_masquerade",
    }
)
# A job network inside these would take the host's routes to the LAN.
LAN_NETWORKS = (ip_network("192.168.0.0/16"),)
TMPFS_OPTION = re.compile(
    r"^(size=\d+[kmg%]?|nr_inodes=\d+[kmg]?|mode=[0-7]{3,4}|uid=\d+|gid=\d+)$"
)
TMPFS_FLAGS = frozenset({"noexec", "exec", "nosuid", "nodev"})
NAME = r"[A-Za-z0-9][A-Za-z0-9_.-]*"
IMAGE = r"[A-Za-z0-9][A-Za-z0-9_./:@-]*"
CONTAINER_SUBPATHS = frozenset(
    {
        "json",
        "top",
        "logs",
        "changes",
        "export",
        "stats",
        "resize",
        "start",
        "stop",
        "restart",
        "kill",
        "update",
        "rename",
        "pause",
        "unpause",
        "attach",
        "attach/ws",
        "wait",
        "archive",
        "exec",
    }
)
VERSION_PREFIX = re.compile(r"^/v\d+\.\d+(?=/)")
# Image names a job may not create, retag, import or delete: what rorch itself runs.
# Runners also start by digest (docker_client), so a lookalike tag would not be used.
PROTECTED_IMAGE_PREFIXES = tuple(
    p.strip()
    for p in os.environ.get(
        "RORCH_PROXY_PROTECTED_IMAGES", "ghcr.io/mechemsi/rorch-,rorch-,gh-runner"
    ).split(",")
    if p.strip()
)
# Query keys a build may carry (deny by default). No remote (the daemon would fetch a
# URL from the host's network), no isolation or cgroupparent; networkmode is checked.
BUILD_QUERY_KEYS = frozenset(
    {
        "t",
        "dockerfile",
        "q",
        "nocache",
        "cachefrom",
        "pull",
        "rm",
        "forcerm",
        "memory",
        "memswap",
        "cpushares",
        "cpusetcpus",
        "cpuperiod",
        "cpuquota",
        "buildargs",
        "shmsize",
        "squash",
        "labels",
        "networkmode",
        "platform",
        "target",
        "outputs",
        "version",
        "session",
        "buildid",
        "extrahosts",
        "ulimits",
    }
)
BUILD_NETWORK_MODES = frozenset({"", "default", "bridge", "none"})
IMAGE_CREATE_KEYS = frozenset(
    {"fromImage", "fromSrc", "repo", "tag", "message", "changes", "platform"}
)
# What `docker info` keeps: the daemon's shape, nothing about other jobs' objects.
INFO_FIELDS = (
    "ID",
    "Name",
    "ServerVersion",
    "OperatingSystem",
    "OSType",
    "OSVersion",
    "Architecture",
    "KernelVersion",
    "NCPU",
    "MemTotal",
    "Driver",
    "DriverStatus",
    "CgroupDriver",
    "CgroupVersion",
    "DefaultRuntime",
    "SecurityOptions",
    "IndexServerAddress",
    "RegistryConfig",
    "Experimental",
    "LoggingDriver",
    "DockerRootDir",
    "Plugins",
    "Warnings",
)


class RefusedError(Exception):
    """A call the proxy will not forward; status and message go back to the client."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


@dataclass(frozen=True)
class Runner:
    """The caller of one proxy socket, and what it may mount."""

    name: str
    socket_host_path: str
    work_volume: str = ""
    image: str = ""
    host_binds: frozenset[str] = frozenset()


class Lookup(Protocol):
    async def inspect(self, kind: str, ref: str) -> dict[str, Any] | None: ...

    async def create_volume(self, name: str, labels: dict[str, str]) -> bool: ...

    async def info(self) -> dict[str, Any]: ...


@dataclass
class Request:
    method: str
    path: str
    query: str = ""
    body: bytes | None = None


@dataclass
class Decision:
    """Forward the call, with the path, query or body replaced where set."""

    path: str | None = None
    query: str | None = None
    body: bytes | None = None
    # Answer the client with this JSON instead of forwarding the call.
    reply: dict[str, Any] | None = None


Handler = Callable[["Policy", Request, re.Match[str]], Awaitable[Decision]]


BodyRule = Callable[[re.Match[str]], bool]


@dataclass(frozen=True)
class Route:
    methods: frozenset[str]
    pattern: re.Pattern[str]
    handler: Handler
    needs_body: BodyRule


def split_version(path: str) -> tuple[str, str]:
    """('/v1.47', '/containers/json') for a versioned path, ('', path) otherwise."""
    match = VERSION_PREFIX.match(path)
    if not match:
        return "", path
    return match.group(0), path[match.end() :]


def check_path(path: str) -> None:
    """Refuse anything a router could read differently from this proxy."""
    if not path.startswith("/") or "%" in path or "\\" in path:
        raise RefusedError(400, "rorch docker proxy: malformed path")
    if any(seg in ("", ".", "..") for seg in path.split("/")[1:]):
        raise RefusedError(400, "rorch docker proxy: malformed path")


def _json_object(body: bytes | None) -> dict[str, Any]:
    if not body:
        return {}
    try:
        data = json.loads(body)
    except ValueError as exc:
        raise RefusedError(400, "rorch docker proxy: request body is not JSON") from exc
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise RefusedError(400, "rorch docker proxy: request body is not a JSON object")
    return data


def _dict(value: object, what: str) -> dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise RefusedError(400, f"rorch docker proxy: {what} must be an object")
    return value


def _list(value: object, what: str) -> list[Any]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise RefusedError(400, f"rorch docker proxy: {what} must be a list")
    return value


def _refuse(what: str) -> RefusedError:
    return RefusedError(403, f"rorch docker proxy: {what} is not allowed for CI jobs")


def _parse_filters(raw: str) -> dict[str, list[str]]:
    try:
        data = json.loads(raw) if raw else {}
    except ValueError as exc:
        raise RefusedError(400, "rorch docker proxy: filters is not JSON") from exc
    if not isinstance(data, dict):
        raise RefusedError(400, "rorch docker proxy: filters must be an object")
    out: dict[str, list[str]] = {}
    for key, value in data.items():
        if isinstance(value, dict):
            out[key] = [k for k, v in value.items() if v]
        elif isinstance(value, list) and all(isinstance(v, str) for v in value):
            out[key] = list(value)
        else:
            raise RefusedError(400, "rorch docker proxy: unreadable filters")
    return out


def with_owner_filter(query: str, owner: str) -> str:
    """The query with `label=OWNER_LABEL=<owner>` added to its filters."""
    rest: list[tuple[str, str]] = []
    filters: dict[str, list[str]] = {}
    for key, value in parse_qsl(query, keep_blank_values=True):
        if key == "filters":
            for name, values in _parse_filters(value).items():
                filters.setdefault(name, []).extend(values)
        else:
            rest.append((key, value))
    filters.setdefault("label", []).append(f"{OWNER_LABEL}={owner}")
    rest.append(("filters", json.dumps(filters)))
    return urlencode(rest)


def _labels_of(kind: str, info: dict[str, Any]) -> dict[str, Any]:
    holder = info.get("Config") if kind == "containers" else info
    labels = holder.get("Labels") if isinstance(holder, dict) else None
    return labels if isinstance(labels, dict) else {}


def _stamp(labels: object, owner: str) -> dict[str, Any]:
    out = dict(_dict(labels, "Labels"))
    out[OWNER_LABEL] = owner
    return out


def _split_bind(bind: object) -> tuple[str, str, set[str]]:
    if not isinstance(bind, str):
        raise RefusedError(400, "rorch docker proxy: unreadable bind")
    parts = bind.split(":")
    if len(parts) not in (2, 3) or not parts[0] or not parts[1]:
        raise _refuse(f"bind {bind!r}")
    options = set(parts[2].split(",")) if len(parts) == 3 else set()
    return parts[0], parts[1], options


def _join_bind(source: str, target: str, options: set[str]) -> str:
    return ":".join([source, target, ",".join(sorted(options))] if options else [source, target])


def _check_propagation(value: object) -> None:
    if value in ("shared", "rshared"):
        raise _refuse(f"mount propagation {value}")


def _caps(value: object) -> None:
    for cap in _list(value, "CapAdd"):
        name = str(cap).upper().removeprefix("CAP_")
        if name not in DEFAULT_CAPS:
            raise _refuse(f"capability {cap}")


def _check_tmpfs_options(options: dict[str, Any]) -> None:
    if set(options) - {"type", "device", "o"}:
        raise _refuse("volume driver options other than tmpfs")
    if options.get("type") != "tmpfs" or options.get("device") != "tmpfs":
        raise _refuse("volume driver options other than tmpfs")
    for token in str(options.get("o", "")).split(","):
        if token and token not in TMPFS_FLAGS and not TMPFS_OPTION.match(token):
            raise _refuse(f"tmpfs volume option {token}")


def _check_subnets(ipam: dict[str, Any]) -> None:
    if ipam.get("Driver") not in (None, "", "default"):
        raise _refuse("IPAM driver")
    for entry in _list(ipam.get("Config"), "IPAM.Config"):
        subnet = _dict(entry, "IPAM.Config entry").get("Subnet")
        if not subnet:
            continue
        try:
            net = ip_network(str(subnet), strict=False)
        except ValueError as exc:
            raise RefusedError(400, "rorch docker proxy: unreadable subnet") from exc
        if any(net.overlaps(lan) for lan in LAN_NETWORKS):
            raise _refuse(f"subnet {subnet} inside the LAN")


@dataclass
class Policy:
    """Decides one runner's calls; `lookup` reads the real daemon."""

    runner: Runner
    lookup: Lookup
    routes: tuple[Route, ...] = field(default_factory=lambda: ROUTES)

    def needs_body(self, method: str, path: str) -> bool:
        """Whether deciding this call needs its request body (read whole, size-capped)."""
        try:
            route, match = self.route(method, path)
        except RefusedError:
            return False
        return route.needs_body(match)

    def route(self, method: str, path: str) -> tuple[Route, re.Match[str]]:
        for route in self.routes:
            match = route.pattern.fullmatch(path)
            if match and method in route.methods:
                return route, match
        raise _refuse(f"{method} {path}")

    async def decide(self, request: Request) -> Decision:
        """The forwarded form of `request`, or RefusedError."""
        route, match = self.route(request.method, request.path)
        return await route.handler(self, request, match)

    # ── ownership ──────────────────────────────────────────────────────────

    async def owned(self, kind: str, ref: str) -> dict[str, Any]:
        info = await self.lookup.inspect(kind, ref)
        if info is None:
            raise RefusedError(404, f"rorch docker proxy: no such {kind.rstrip('s')} {ref}")
        if _labels_of(kind, info).get(OWNER_LABEL) != self.runner.name:
            raise RefusedError(
                403, f"rorch docker proxy: {kind.rstrip('s')} {ref} is not this job's"
            )
        return info

    async def owned_exec(self, exec_id: str) -> None:
        info = await self.lookup.inspect("exec", exec_id)
        if info is None:
            raise RefusedError(404, f"rorch docker proxy: no such exec {exec_id}")
        await self.owned("containers", str(info.get("ContainerID", "")))

    async def owned_volume(self, name: str, *, create: bool) -> None:
        info = await self.lookup.inspect("volumes", name)
        if info is None and create:
            if await self.lookup.create_volume(name, {OWNER_LABEL: self.runner.name}):
                return
            raise RefusedError(500, f"rorch docker proxy: could not create volume {name}")
        await self.owned("volumes", name)

    async def owned_network(self, ref: str) -> None:
        if ref not in ("", "default", "bridge", "none"):
            await self.owned("networks", ref)

    # ── container create ───────────────────────────────────────────────────

    async def check_mode(self, key: str, value: object) -> None:
        mode = str(value or "")
        if mode == "host":
            raise _refuse(f"{key} host")
        if mode.startswith("container:"):
            await self.owned("containers", mode.removeprefix("container:"))
        elif key == "NetworkMode":
            await self.owned_network(mode)
        elif key == "UsernsMode" and mode:
            raise _refuse(f"{key} {mode}")

    async def check_host_config(self, host: dict[str, Any]) -> None:
        if host.get("Privileged"):
            raise _refuse("privileged")
        _caps(host.get("CapAdd"))
        for key in ("NetworkMode", "PidMode", "IpcMode", "UTSMode", "UsernsMode", "CgroupnsMode"):
            await self.check_mode(key, host.get(key))
        for key in ("Devices", "DeviceRequests", "DeviceCgroupRules", "Annotations"):
            if host.get(key):
                raise _refuse(key)
        for key in ("MaskedPaths", "ReadonlyPaths"):
            if host.get(key) is not None:
                raise _refuse(key)
        for key in ("CgroupParent", "Cgroup", "VolumeDriver"):
            if host.get(key):
                raise _refuse(key)
        if host.get("Runtime") not in (None, "", "runc"):
            raise _refuse(f"runtime {host.get('Runtime')}")
        for opt in _list(host.get("SecurityOpt"), "SecurityOpt"):
            if opt not in ALLOWED_SECURITY_OPTS:
                raise _refuse(f"security option {opt}")
        oom = host.get("OomScoreAdj")
        if isinstance(oom, int) and oom < 0:
            raise _refuse("a negative OomScoreAdj")
        log_type = _dict(host.get("LogConfig"), "LogConfig").get("Type") or ""
        if log_type not in ALLOWED_LOG_DRIVERS:
            raise _refuse(f"log driver {log_type}")
        for ref in _list(host.get("VolumesFrom"), "VolumesFrom"):
            await self.owned("containers", str(ref).split(":")[0])
        for link in _list(host.get("Links"), "Links"):
            await self.owned("containers", str(link).split(":")[0].lstrip("/"))
        await self.rewrite_mounts(host)

    async def rewrite_mounts(self, host: dict[str, Any]) -> None:
        binds: list[str] = []
        mounts: list[dict[str, Any]] = []
        for bind in _list(host.get("Binds"), "Binds"):
            source, target, options = _split_bind(bind)
            for opt in options:
                _check_propagation(opt)
            if source.startswith("/"):
                mapped = self.host_source(source, target, "ro" in options)
                if isinstance(mapped, dict):
                    mounts.append(mapped)
                else:
                    binds.append(_join_bind(mapped, target, options))
            else:
                await self.owned_volume(source, create=True)
                binds.append(bind)
        for raw in _list(host.get("Mounts"), "Mounts"):
            mounts.append(await self.mount(_dict(raw, "Mounts entry")))
        if "Binds" in host or binds:
            host["Binds"] = binds
        if "Mounts" in host or mounts:
            host["Mounts"] = mounts

    async def mount(self, mount: dict[str, Any]) -> dict[str, Any]:
        kind = mount.get("Type")
        if kind == "bind":
            _check_propagation(_dict(mount.get("BindOptions"), "BindOptions").get("Propagation"))
            source, target = str(mount.get("Source", "")), str(mount.get("Target", ""))
            mapped = self.host_source(source, target, bool(mount.get("ReadOnly")))
            if isinstance(mapped, dict):
                return mapped
            return {**mount, "Source": mapped}
        if kind == "volume":
            options = _dict(mount.get("VolumeOptions"), "VolumeOptions")
            if _dict(options.get("DriverConfig"), "DriverConfig"):
                raise _refuse("volume driver config in a mount")
            if mount.get("Source"):
                await self.owned_volume(str(mount["Source"]), create=True)
            return mount
        if kind in ("tmpfs", "image"):
            return mount
        raise _refuse(f"mount type {kind}")

    def host_source(self, source: str, target: str, read_only: bool) -> str | dict[str, Any]:
        """A host path as this runner may mount it: a path, or a Mounts entry replacing it."""
        if not source.startswith("/") or ".." in source.split("/"):
            raise _refuse(f"bind mount of {source}")
        path = posixpath.normpath(source)
        runner = self.runner
        if path in HOST_DOCKER_SOCKETS or path == runner.socket_host_path:
            return runner.socket_host_path
        if (path == WORK_DIR or path.startswith(WORK_DIR + "/")) and runner.work_volume:
            options: dict[str, Any] = {"NoCopy": True}
            sub = path[len(WORK_DIR) :].lstrip("/")
            if sub:
                options["Subpath"] = sub
            return {
                "Type": "volume",
                "Source": runner.work_volume,
                "Target": target,
                "ReadOnly": read_only,
                "VolumeOptions": options,
            }
        if (path == EXTERNALS_DIR or path.startswith(EXTERNALS_DIR + "/")) and runner.image:
            return {
                "Type": "image",
                "Source": runner.image,
                "Target": target,
                "ReadOnly": True,
                "ImageOptions": {"Subpath": path.lstrip("/")},
            }
        if path in runner.host_binds:
            return path
        raise _refuse(f"bind mount of {source}")

    async def check_networking(self, body: dict[str, Any]) -> None:
        networking = _dict(body.get("NetworkingConfig"), "NetworkingConfig")
        for ref in _dict(networking.get("EndpointsConfig"), "EndpointsConfig"):
            await self.owned_network(ref)


# ── handlers ───────────────────────────────────────────────────────────────


async def _pass(policy: Policy, request: Request, match: re.Match[str]) -> Decision:
    return Decision()


async def _owner_filtered(policy: Policy, request: Request, match: re.Match[str]) -> Decision:
    return Decision(query=with_owner_filter(request.query, policy.runner.name))


async def _create_container(policy: Policy, request: Request, match: re.Match[str]) -> Decision:
    body = _json_object(request.body)
    host = _dict(body.get("HostConfig"), "HostConfig")
    await policy.check_host_config(host)
    await policy.check_networking(body)
    body["HostConfig"] = host
    body["Labels"] = _stamp(body.get("Labels"), policy.runner.name)
    return Decision(body=json.dumps(body).encode())


async def _container_call(policy: Policy, request: Request, match: re.Match[str]) -> Decision:
    ref, sub = match.group("ref"), match.group("sub") or ""
    if sub and sub not in CONTAINER_SUBPATHS:
        raise _refuse(f"{request.method} /containers/{{id}}/{sub}")
    if request.method == "DELETE" and sub:
        raise _refuse(f"DELETE /containers/{{id}}/{sub}")
    info = await policy.owned("containers", ref)
    body = request.body
    if sub == "exec":
        exec_body = _json_object(body)
        if exec_body.get("Privileged"):
            raise _refuse("privileged exec")
    elif sub == "start" and _json_object(body):
        raise _refuse("a start request with a body")
    elif sub == "update":
        update = _json_object(body)
        for key in ("Devices", "DeviceCgroupRules", "DeviceRequests", "CgroupParent"):
            if update.get(key):
                raise _refuse(f"update of {key}")
    suffix = f"/{sub}" if sub else ""
    return Decision(path=f"/containers/{info['Id']}{suffix}")


async def _commit(policy: Policy, request: Request, match: re.Match[str]) -> Decision:
    query = parse_qsl(request.query, keep_blank_values=True)
    refs = [v for k, v in query if k == "container"]
    if len(refs) != 1:
        raise _refuse("commit without exactly one container")
    info = await policy.owned("containers", refs[0])
    rest = [(k, v) for k, v in query if k != "container"] + [("container", info["Id"])]
    return Decision(query=urlencode(rest))


async def _exec_call(policy: Policy, request: Request, match: re.Match[str]) -> Decision:
    await policy.owned_exec(match.group("id"))
    return Decision()


def _protected(image: str) -> bool:
    name = image.removeprefix("docker.io/").removeprefix("library/")
    return any(name.startswith(prefix) for prefix in PROTECTED_IMAGE_PREFIXES)


def _query(request: Request, allowed: frozenset[str], what: str) -> list[tuple[str, str]]:
    pairs = parse_qsl(request.query, keep_blank_values=True)
    for key, _ in pairs:
        if key not in allowed:
            raise _refuse(f"{what} option {key}")
    return pairs


async def _build(policy: Policy, request: Request, match: re.Match[str]) -> Decision:
    for key, value in _query(request, BUILD_QUERY_KEYS, "build"):
        if key == "networkmode" and value not in BUILD_NETWORK_MODES:
            raise _refuse(f"build networkmode {value}")
        if key == "version" and value != "2":
            raise _refuse("the legacy builder (version 1)")
        if key == "t" and _protected(value):
            raise _refuse(f"build tag {value}")
    return Decision()


async def _image_create(policy: Policy, request: Request, match: re.Match[str]) -> Decision:
    pairs = _query(request, IMAGE_CREATE_KEYS, "image create")
    values = dict(pairs)
    if "fromSrc" in values and values["fromSrc"] != "-":
        raise _refuse("image import from a URL")
    if "fromSrc" in values and _protected(values.get("repo", "")):
        raise _refuse(f"image import as {values.get('repo')}")
    return Decision()


async def _image_tag(policy: Policy, request: Request, match: re.Match[str]) -> Decision:
    repo = dict(parse_qsl(request.query, keep_blank_values=True)).get("repo", "")
    if _protected(repo) or _protected(match.group("name")):
        raise _refuse(f"retagging {match.group('name')} as {repo}")
    return Decision()


async def _image_delete(policy: Policy, request: Request, match: re.Match[str]) -> Decision:
    if _protected(match.group("name")):
        raise _refuse(f"deleting {match.group('name')}")
    return Decision()


async def _image_prune(policy: Policy, request: Request, match: re.Match[str]) -> Decision:
    """Prune, but never what rorch marks to keep (the runner image)."""
    rest = [(k, v) for k, v in parse_qsl(request.query, keep_blank_values=True) if k != "filters"]
    filters: dict[str, list[str]] = {}
    for key, value in parse_qsl(request.query, keep_blank_values=True):
        if key == "filters":
            for name, values in _parse_filters(value).items():
                filters.setdefault(name, []).extend(values)
    filters.setdefault("label!", []).append("rorch.keep=true")
    return Decision(query=urlencode([*rest, ("filters", json.dumps(filters))]))


async def _info(policy: Policy, request: Request, match: re.Match[str]) -> Decision:
    info = await policy.lookup.info()
    trimmed = {key: info[key] for key in INFO_FIELDS if key in info}
    trimmed["Swarm"] = {"LocalNodeState": "inactive"}
    return Decision(reply=trimmed)


async def _create_network(policy: Policy, request: Request, match: re.Match[str]) -> Decision:
    body = _json_object(request.body)
    if body.get("Driver") not in (None, "", "bridge"):
        raise _refuse(f"network driver {body.get('Driver')}")
    if body.get("ConfigFrom") or body.get("ConfigOnly") or body.get("Ingress"):
        raise _refuse("swarm or config-only networks")
    if body.get("Scope") not in (None, "", "local"):
        raise _refuse(f"network scope {body.get('Scope')}")
    for key in _dict(body.get("Options"), "Options"):
        if key not in ALLOWED_NETWORK_OPTIONS:
            raise _refuse(f"network option {key}")
    _check_subnets(_dict(body.get("IPAM"), "IPAM"))
    body["Labels"] = _stamp(body.get("Labels"), policy.runner.name)
    return Decision(body=json.dumps(body).encode())


async def _network_call(policy: Policy, request: Request, match: re.Match[str]) -> Decision:
    ref, sub = match.group("ref"), match.group("sub")
    info = await policy.owned("networks", ref)
    if sub:
        container = _json_object(request.body).get("Container")
        await policy.owned("containers", str(container or ""))
        return Decision(path=f"/networks/{info['Id']}/{sub}")
    return Decision(path=f"/networks/{info['Id']}")


async def _create_volume(policy: Policy, request: Request, match: re.Match[str]) -> Decision:
    body = _json_object(request.body)
    if body.get("Driver") not in (None, "", "local"):
        raise _refuse(f"volume driver {body.get('Driver')}")
    if body.get("ClusterVolumeSpec"):
        raise _refuse("cluster volumes")
    options = _dict(body.get("DriverOpts"), "DriverOpts")
    if options:
        _check_tmpfs_options(options)
    name = body.get("Name")
    if name:
        if not isinstance(name, str) or not re.fullmatch(NAME, name):
            raise RefusedError(400, "rorch docker proxy: unreadable volume name")
        if await policy.lookup.inspect("volumes", name) is not None:
            await policy.owned("volumes", name)
    body["Labels"] = _stamp(body.get("Labels"), policy.runner.name)
    return Decision(body=json.dumps(body).encode())


async def _volume_call(policy: Policy, request: Request, match: re.Match[str]) -> Decision:
    await policy.owned("volumes", match.group("name"))
    return Decision()


def _always(match: re.Match[str]) -> bool:
    return True


def _never(match: re.Match[str]) -> bool:
    return False


def _container_body(match: re.Match[str]) -> bool:
    return match.group("sub") in ("exec", "start", "update")


def _route(methods: str, pattern: str, handler: Handler, needs_body: BodyRule = _never) -> Route:
    return Route(frozenset(methods.split()), re.compile(pattern), handler, needs_body)


ROUTES: tuple[Route, ...] = (
    _route("GET HEAD", r"/_ping", _pass),
    _route("GET", r"/version", _pass),
    _route("GET", r"/info", _info),
    _route("GET", r"/events", _owner_filtered),
    _route("POST", r"/auth", _pass),
    # containers
    _route("GET", r"/containers/json", _owner_filtered),
    _route("POST", r"/containers/create", _create_container, needs_body=_always),
    _route("POST", r"/containers/prune", _owner_filtered),
    _route(
        "GET HEAD POST PUT DELETE",
        rf"/containers/(?P<ref>{NAME})(?:/(?P<sub>[a-z]+(?:/ws)?))?",
        _container_call,
        needs_body=_container_body,
    ),
    _route("POST", r"/commit", _commit),
    _route("GET POST", r"/exec/(?P<id>[0-9a-f]{64})/(start|resize|json)", _exec_call),
    # images and builds: a shared cache (README), but rorch's own names are off limits
    _route("GET", r"/images/(json|search|get)", _pass),
    _route("POST", r"/images/create", _image_create),
    _route("POST", r"/images/prune", _image_prune),
    _route("GET", rf"/images/{IMAGE}/(json|history|get)", _pass),
    _route("POST", rf"/images/{IMAGE}/push", _pass),
    _route("POST", rf"/images/(?P<name>{IMAGE})/tag", _image_tag),
    _route("DELETE", rf"/images/(?P<name>{IMAGE})", _image_delete),
    _route("GET", rf"/distribution/{IMAGE}/json", _pass),
    _route("POST", r"/build", _build),
    _route("POST", r"/build/(prune|cancel)", _pass),
    _route("POST", r"/(session|grpc)", _pass),
    # networks
    _route("GET", r"/networks", _owner_filtered),
    _route("POST", r"/networks/create", _create_network, needs_body=_always),
    _route("POST", r"/networks/prune", _owner_filtered),
    _route("GET DELETE", rf"/networks/(?P<ref>{NAME})(?P<sub>)", _network_call),
    _route(
        "POST",
        rf"/networks/(?P<ref>{NAME})/(?P<sub>connect|disconnect)",
        _network_call,
        needs_body=_always,
    ),
    # volumes
    _route("GET", r"/volumes", _owner_filtered),
    _route("POST", r"/volumes/create", _create_volume, needs_body=_always),
    _route("POST", r"/volumes/prune", _owner_filtered),
    _route("GET DELETE", rf"/volumes/(?P<name>{NAME})", _volume_call),
)

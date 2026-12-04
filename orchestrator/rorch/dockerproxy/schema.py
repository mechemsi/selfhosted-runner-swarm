# Copyright (c) 2026 Mechemsi. All rights reserved.
# Licensed under the MIT License. See LICENSE file in the project root.

"""Every query key and body field the proxy forwards. Anything not listed is refused.

Field names follow the Docker Engine API 1.5x Go types (moby api/types), which the
CLI marshals in full, zero values included. ZERO_ONLY fields may be sent but only
empty: the CLI always sends them, a job must not set them.
"""

from typing import Any

from rorch.dockerproxy.errors import RefusedError


def keys(*names: str) -> frozenset[str]:
    return frozenset(names)


CONTAINER_CONFIG = keys(
    "Hostname", "Domainname", "User", "AttachStdin", "AttachStdout", "AttachStderr",
    "ExposedPorts", "Tty", "OpenStdin", "StdinOnce", "Env", "Cmd", "Healthcheck",
    "ArgsEscaped", "Image", "Volumes", "WorkingDir", "Entrypoint", "NetworkDisabled",
    "MacAddress", "OnBuild", "Labels", "StopSignal", "StopTimeout", "Shell",
    "HostConfig", "NetworkingConfig",
)  # fmt: skip
RESOURCES = keys(
    "CpuShares", "Memory", "NanoCpus", "CgroupParent", "BlkioWeight", "BlkioWeightDevice",
    "BlkioDeviceReadBps", "BlkioDeviceWriteBps", "BlkioDeviceReadIOps",
    "BlkioDeviceWriteIOps", "CpuPeriod", "CpuQuota", "CpuRealtimePeriod",
    "CpuRealtimeRuntime", "CpusetCpus", "CpusetMems", "Devices", "DeviceCgroupRules",
    "DeviceRequests", "MemoryReservation", "MemorySwap", "MemorySwappiness",
    "OomKillDisable", "PidsLimit", "Ulimits", "CpuCount", "CpuPercent", "IOMaximumIOps",
    "IOMaximumBandwidth", "KernelMemory", "KernelMemoryTCP",
)  # fmt: skip
HOST_CONFIG = RESOURCES | keys(
    "Binds", "ContainerIDFile", "LogConfig", "NetworkMode", "PortBindings", "RestartPolicy",
    "AutoRemove", "VolumeDriver", "VolumesFrom", "ConsoleSize", "Annotations", "CapAdd",
    "CapDrop", "CgroupnsMode", "Dns", "DnsOptions", "DnsSearch", "ExtraHosts", "GroupAdd",
    "IpcMode", "Cgroup", "Links", "OomScoreAdj", "PidMode", "Privileged", "PublishAllPorts",
    "ReadonlyRootfs", "SecurityOpt", "StorageOpt", "Tmpfs", "UTSMode", "UsernsMode",
    "ShmSize", "Sysctls", "Runtime", "Isolation", "Mounts", "MaskedPaths",
    "ReadonlyPaths", "Init",
)  # fmt: skip
# Allowed in the body only when empty (false, 0, "", [], {} or null).
ZERO_ONLY = keys(
    "Privileged", "VolumeDriver", "Annotations", "Cgroup", "CgroupParent", "StorageOpt",
    "BlkioWeightDevice", "BlkioDeviceReadBps", "BlkioDeviceWriteBps",
    "BlkioDeviceReadIOps", "BlkioDeviceWriteIOps", "CpuRealtimePeriod",
    "CpuRealtimeRuntime", "Devices", "DeviceCgroupRules", "DeviceRequests",
    "KernelMemory", "KernelMemoryTCP",
)  # fmt: skip
UPDATE_CONFIG = RESOURCES | keys("RestartPolicy")
MOUNT = keys(
    "Type", "Source", "Target", "ReadOnly", "Consistency", "BindOptions", "VolumeOptions",
    "ImageOptions", "TmpfsOptions",
)  # fmt: skip
BIND_OPTIONS = keys(
    "Propagation", "NonRecursive", "CreateMountpoint", "ReadOnlyNonRecursive",
    "ReadOnlyForceRecursive",
)  # fmt: skip
VOLUME_OPTIONS = keys("NoCopy", "Labels", "Subpath", "DriverConfig")
IMAGE_OPTIONS = keys("Subpath")
TMPFS_OPTIONS = keys("SizeBytes", "Mode", "Options")
NETWORKING_CONFIG = keys("EndpointsConfig")
LOG_CONFIG = keys("Type", "Config")
IPAM = keys("Driver", "Config", "Options")
IPAM_CONFIG = keys("Subnet", "IPRange", "Gateway", "AuxiliaryAddresses")
ENDPOINT = keys(
    "IPAMConfig", "Links", "Aliases", "DriverOpts", "GwPriority", "NetworkID", "EndpointID",
    "Gateway", "IPAddress", "MacAddress", "IPPrefixLen", "IPv6Gateway", "GlobalIPv6Address",
    "GlobalIPv6PrefixLen", "DNSNames",
)  # fmt: skip
EXEC_CREATE = keys(
    "AttachStdin", "AttachStdout", "AttachStderr", "ConsoleSize", "DetachKeys", "Tty",
    "Env", "Cmd", "Privileged", "User", "WorkingDir",
)  # fmt: skip
EXEC_START = keys("Detach", "Tty", "ConsoleSize")
AUTH = keys(
    "username", "password", "auth", "email", "serveraddress", "identitytoken", "registrytoken"
)  # fmt: skip
NETWORK_CREATE = keys(
    "Name", "CheckDuplicate", "Driver", "Scope", "EnableIPv4", "EnableIPv6", "IPAM",
    "Internal", "Attachable", "Ingress", "ConfigOnly", "ConfigFrom", "Options", "Labels",
)  # fmt: skip
NETWORK_CONNECT = keys("Container", "EndpointConfig", "Force")
VOLUME_CREATE = keys("Name", "Driver", "DriverOpts", "Labels", "ClusterVolumeSpec")

# Query keys per route (the key the route table uses), and per container sub-call.
QUERY: dict[str, frozenset[str]] = {
    "none": keys(),
    "events": keys("since", "until", "filters"),
    "containers/json": keys("all", "limit", "size", "filters"),
    "containers/create": keys("name", "platform"),
    "prune": keys("filters"),
    "commit": keys("container", "repo", "tag", "comment", "author", "pause", "changes"),
    "exec": keys("h", "w"),
    "images/json": keys("all", "filters", "shared-size", "digests", "manifests"),
    "images/search": keys("term", "limit", "filters"),
    "images/get": keys("names", "platform"),
    "images/create": keys("fromImage", "fromSrc", "repo", "tag", "message", "changes", "platform"),
    "image/read": keys("platform", "manifests"),
    "image/push": keys("tag", "platform"),
    "image/tag": keys("repo", "tag"),
    "image/delete": keys("force", "noprune", "platforms"),
    "build": keys(
        "t", "dockerfile", "q", "nocache", "cachefrom", "pull", "rm", "forcerm", "memory",
        "memswap", "cpushares", "cpusetcpus", "cpuperiod", "cpuquota", "buildargs",
        "shmsize", "squash", "labels", "networkmode", "platform", "target", "outputs",
        "version", "session", "buildid", "extrahosts", "ulimits",
    ),
    "build/prune": keys(
        "all", "keep-storage", "reserved-space", "max-used-space", "min-free-space", "filters"
    ),
    "build/cancel": keys("id"),
    "networks/inspect": keys("verbose", "scope"),
    "volumes/delete": keys("force"),
}  # fmt: skip
CONTAINER_QUERY: dict[str, frozenset[str]] = {
    "": keys("v", "force", "link"),
    "json": keys("size"),
    "logs": keys("follow", "stdout", "stderr", "since", "until", "timestamps", "tail", "details"),
    "top": keys("ps_args"),
    "stats": keys("stream", "one-shot"),
    "resize": keys("h", "w"),
    "start": keys("detachKeys"),
    "stop": keys("t", "signal"),
    "restart": keys("t", "signal"),
    "kill": keys("signal"),
    "rename": keys("name"),
    "attach": keys("detachKeys", "logs", "stream", "stdin", "stdout", "stderr"),
    "attach/ws": keys("detachKeys", "logs", "stream", "stdin", "stdout", "stderr"),
    "wait": keys("condition"),
    "archive": keys("path", "noOverwriteDirNonDir", "copyUIDGID"),
}  # fmt: skip


def only(data: dict[str, Any], allowed: frozenset[str], what: str) -> None:
    """Refuse any field of `data` outside `allowed`, and a non-empty ZERO_ONLY field."""
    for key, value in data.items():
        if key not in allowed:
            raise RefusedError(403, f"rorch docker proxy: {what} field {key} is not allowed")
        if key in ZERO_ONLY and value:
            raise RefusedError(403, f"rorch docker proxy: {what} field {key} is not allowed")

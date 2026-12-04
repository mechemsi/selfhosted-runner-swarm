# Copyright (c) 2026 Mechemsi. All rights reserved.
# Licensed under the MIT License. See LICENSE file in the project root.

"""Image names a runner may write: only its own namespace, as Docker normalizes names.

A proxied job may tag, commit, import, build (`t=`, `outputs` name) and delete only
references that normalize to docker.io/rorch-job/<runner>/... . Everything else in
the shared image store is read-only to it: pulls, inspects, runs.
"""

import ipaddress
import re

NAMESPACE_ROOT = "rorch-job"
# Docker's reference grammar, enough to normalize; anything else is refused.
COMPONENT = r"[a-z0-9]+(?:(?:[._]|__|-+)[a-z0-9]+)*"
DOMAIN = r"(?:[a-zA-Z0-9-]+(?:\.[a-zA-Z0-9-]+)*|\[[0-9a-fA-F:]+\])(?::[0-9]+)?"
REFERENCE = re.compile(
    rf"^(?:(?P<domain>{DOMAIN})/)?(?P<path>{COMPONENT}(?:/{COMPONENT})*)"
    r"(?::(?P<tag>[\w][\w.-]{0,127}))?(?:@(?P<digest>sha256:[0-9a-f]{64}))?$"
)


def normalize(reference: str) -> str | None:
    """Docker's full repository name for `reference` (no tag), or None if unreadable."""
    first, slash, _ = reference.partition("/")
    has_domain = bool(slash) and ("." in first or ":" in first or first == "localhost")
    match = REFERENCE.match(reference if has_domain else f"docker.io/{reference}")
    if not match:
        return None
    domain, path = match.group("domain"), match.group("path")
    if domain in ("docker.io", "index.docker.io", "registry-1.docker.io"):
        domain = "docker.io"
        if "/" not in path:
            path = f"library/{path}"
    return f"{domain}/{path}"


def namespace(runner: str) -> str:
    return f"docker.io/{NAMESPACE_ROOT}/{runner}/"


def in_namespace(reference: str, runner: str) -> bool:
    name = normalize(reference)
    return name is not None and name.startswith(namespace(runner))


def public_registry(reference: str) -> bool:
    """Whether pulling or pushing `reference` reaches a registry on the internet.

    The daemon talks to the registry from the host's network, so a name whose domain
    is an IP literal, localhost or a single label (a LAN host) is refused.
    """
    name = normalize(reference)
    return name is not None and public_host(name.split("/", 1)[0])


def public_host(host: str) -> bool:
    """A registry host name that is not an IP on the LAN, localhost or a single label.

    ponytail: a name check only; DNS can still point a public-looking name at the LAN,
    so the daemon's egress to the LAN must be blocked at the network layer as well.
    """
    host = host.lower()
    if host.startswith("["):
        host = host[1:].split("]", 1)[0]
    elif host.count(":") == 1:
        host = host.split(":", 1)[0]
    try:
        return ipaddress.ip_address(host).is_global
    except ValueError:
        return "." in host and not host.endswith((".local", ".lan", ".internal", ".localhost"))

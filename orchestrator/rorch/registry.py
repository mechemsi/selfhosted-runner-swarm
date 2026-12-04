# Copyright (c) 2026 Mechemsi. All rights reserved.
# Licensed under the MIT License. See LICENSE file in the project root.

"""Resolve an image tag to the digest its registry serves (anonymous pull token).

docker_proxy pools start runners by that digest, so a lookalike image a job
tagged or built under the runner image's name on the shared daemon is never run.
"""

import json
import logging
import re
import urllib.error
import urllib.parse
import urllib.request

log = logging.getLogger(__name__)

MANIFEST_TYPES = ", ".join(
    [
        "application/vnd.oci.image.index.v1+json",
        "application/vnd.docker.distribution.manifest.list.v2+json",
        "application/vnd.oci.image.manifest.v1+json",
        "application/vnd.docker.distribution.manifest.v2+json",
    ]
)
TIMEOUT = 15
DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")


def split_reference(image: str) -> tuple[str, str, str] | None:
    """('ghcr.io', 'owner/name', 'tag') for a registry reference with a tag, else None."""
    if "@" in image:
        return None
    registry, _, rest = image.partition("/")
    if ("." not in registry and ":" not in registry) or not rest:
        return None
    name, _, tag = rest.rpartition(":")
    if not name or "/" in tag:
        return None
    return registry, name, tag


def _bearer_token(challenge: str) -> str | None:
    params = dict(re.findall(r'(\w+)="([^"]*)"', challenge))
    realm = params.pop("realm", "")
    if not challenge.lower().startswith("bearer ") or not realm.startswith("https://"):
        return None
    with urllib.request.urlopen(
        f"{realm}?{urllib.parse.urlencode(params)}", timeout=TIMEOUT
    ) as response:
        data = json.loads(response.read())
    token = data.get("token") or data.get("access_token")
    return token if isinstance(token, str) else None


def _head(url: str, token: str | None) -> urllib.request.Request:
    headers = {"Accept": MANIFEST_TYPES}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return urllib.request.Request(url, method="HEAD", headers=headers)


def resolve_digest(image: str) -> str | None:
    """The registry's digest for `image` (registry/name:tag), or None if unknown."""
    parts = split_reference(image)
    if parts is None:
        return None
    registry, name, tag = parts
    url = f"https://{registry}/v2/{name}/manifests/{tag}"
    token = None
    try:
        for _ in range(2):
            try:
                with urllib.request.urlopen(_head(url, token), timeout=TIMEOUT) as response:
                    digest = response.headers.get("Docker-Content-Digest", "")
                    return digest if DIGEST.match(digest) else None
            except urllib.error.HTTPError as exc:
                if exc.code != 401 or token is not None:
                    raise
                token = _bearer_token(exc.headers.get("WWW-Authenticate", ""))
                if token is None:
                    raise
    except (urllib.error.URLError, OSError, ValueError) as exc:
        log.warning("Could not resolve %s to a digest: %s", image, exc)
    return None

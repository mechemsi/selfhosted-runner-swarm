# Copyright (c) 2026 Mechemsi. All rights reserved.
# Licensed under the MIT License. See LICENSE file in the project root.

"""The proxy's own calls to the real Docker daemon: lookups, volume creation, cleanup."""

import asyncio
import json
from typing import Any
from urllib.parse import quote, urlencode

from rorch.dockerproxy.policy import OWNER_LABEL, RefusedError

INSPECT_PATHS = {
    "images": "/images/{ref}/json",
    "containers": "/containers/{ref}/json",
    "exec": "/exec/{ref}/json",
    "networks": "/networks/{ref}",
    "volumes": "/volumes/{ref}",
}
LOOKUP_TIMEOUT = 15


def _decode_chunked(data: bytes) -> bytes:
    out = bytearray()
    while data:
        size_line, _, data = data.partition(b"\r\n")
        size = int(size_line.split(b";")[0], 16)
        if size == 0:
            break
        out += data[:size]
        data = data[size + 2 :]
    return bytes(out)


class Daemon:
    """Talks HTTP to the host socket; one connection per call, as the proxy does."""

    def __init__(self, socket_path: str) -> None:
        self.socket_path = socket_path

    async def open(self) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        return await asyncio.open_unix_connection(self.socket_path, limit=2**20)

    async def request(
        self, method: str, path: str, body: dict[str, Any] | None = None
    ) -> tuple[int, bytes]:
        return await asyncio.wait_for(self._request(method, path, body), LOOKUP_TIMEOUT)

    async def _request(
        self, method: str, path: str, body: dict[str, Any] | None
    ) -> tuple[int, bytes]:
        reader, writer = await self.open()
        try:
            payload = json.dumps(body).encode() if body is not None else b""
            head = f"{method} {path} HTTP/1.1\r\nHost: docker\r\nConnection: close\r\n"
            if body is not None:
                head += f"Content-Type: application/json\r\nContent-Length: {len(payload)}\r\n"
            writer.write(head.encode() + b"\r\n" + payload)
            await writer.drain()
            raw = await reader.read()
        finally:
            writer.close()
            await writer.wait_closed()
        response_head, _, content = raw.partition(b"\r\n\r\n")
        status = int(response_head.split(b" ")[1])
        if b"transfer-encoding: chunked" in response_head.lower():
            content = _decode_chunked(content)
        return status, content

    async def inspect(self, kind: str, ref: str) -> dict[str, Any] | None:
        if not ref:
            return None
        path = INSPECT_PATHS[kind].format(ref=quote(ref, safe="/:@"))
        status, content = await self.request("GET", path)
        if status == 404:
            return None
        if status != 200:
            raise RefusedError(502, f"rorch docker proxy: daemon answered {status} to a lookup")
        data = json.loads(content)
        return data if isinstance(data, dict) else None

    async def image(self, ref: str) -> dict[str, Any] | None:
        return await self.inspect("images", ref)

    async def create_volume(self, name: str, labels: dict[str, str]) -> bool:
        status, _ = await self.request("POST", "/volumes/create", {"Name": name, "Labels": labels})
        return status == 201

    async def info(self) -> dict[str, Any]:
        status, content = await self.request("GET", "/info")
        if status != 200:
            raise RefusedError(502, f"rorch docker proxy: daemon answered {status} to /info")
        data = json.loads(content)
        return data if isinstance(data, dict) else {}

    async def owned_ids(self, kind: str, owner: str) -> list[str]:
        """IDs (names for volumes) of everything carrying `owner`'s label."""
        filters = urlencode({"filters": json.dumps({"label": [f"{OWNER_LABEL}={owner}"]})})
        path = {"containers": "/containers/json?all=1&", "networks": "/networks?"}.get(
            kind, "/volumes?"
        )
        status, content = await self.request("GET", path + filters)
        if status != 200:
            return []
        data = json.loads(content)
        if kind == "volumes":
            return [v["Name"] for v in (data.get("Volumes") or [])]
        return [item["Id"] for item in data]

    async def remove_owned(self, owner: str) -> int:
        """Remove every container, network and volume a gone runner left; returns the count."""
        removed = 0
        for kind, suffix in (("containers", "?force=1&v=1"), ("networks", ""), ("volumes", "")):
            for ref in await self.owned_ids(kind, owner):
                status, _ = await self.request("DELETE", f"/{kind}/{quote(ref)}{suffix}")
                removed += status in (200, 204)
        return removed

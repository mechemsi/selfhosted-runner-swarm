# Copyright (c) 2026 Mechemsi. All rights reserved.
# Licensed under the MIT License. See LICENSE file in the project root.

"""HTTP/1.1 over a unix socket, one request per client connection.

Every forwarded request carries `Connection: close`, so the daemon answers
exactly one request per connection and the proxy never has to find where one
response ends. A request body is framed (Content-Length or chunked) and
forwarded exactly; whatever the client sends after it is dropped, so no
second request can ride along unchecked. Only when the daemon switches
protocols (101: exec/attach streams, BuildKit's /grpc and /session) or
answers attach/exec start with a raw stream do the two sides get piped
byte for byte, and by then the connection carries that stream, not HTTP.
"""

import asyncio
import contextlib
import json
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from rorch.dockerproxy.policy import (
    Decision,
    Policy,
    RefusedError,
    Request,
    check_path,
    split_version,
)

log = logging.getLogger(__name__)

MAX_HEAD = 64 * 1024
MAX_INSPECTED_BODY = 8 * 1024 * 1024
PIPE_CHUNK = 64 * 1024
HOP_HEADERS = frozenset(
    {"connection", "keep-alive", "proxy-connection", "transfer-encoding", "content-length", "te"}
)
RAW_STREAM_TYPES = (
    "application/vnd.docker.raw-stream",
    "application/vnd.docker.multiplexed-stream",
)


class BadRequestError(Exception):
    pass


@dataclass
class Head:
    method: str
    target: str
    version: str
    headers: list[tuple[str, str]]

    def header(self, name: str) -> str | None:
        values = [v for k, v in self.headers if k.lower() == name]
        if len(values) > 1 and name in ("content-length", "transfer-encoding", "host"):
            raise BadRequestError(f"duplicate {name}")
        return values[0] if values else None

    @property
    def upgrade(self) -> bool:
        connection = (self.header("connection") or "").lower()
        return bool(self.header("upgrade")) and "upgrade" in connection


async def read_head(reader: asyncio.StreamReader) -> bytes:
    try:
        return await reader.readuntil(b"\r\n\r\n")
    except asyncio.LimitOverrunError as exc:
        raise BadRequestError("header too large") from exc


def parse_head(raw: bytes) -> Head:
    try:
        text = raw.decode("latin-1")
    except UnicodeDecodeError as exc:  # pragma: no cover - latin-1 decodes any byte
        raise BadRequestError("undecodable header") from exc
    lines = text[:-4].split("\r\n")
    parts = lines[0].split(" ")
    if len(parts) != 3 or parts[2] not in ("HTTP/1.1", "HTTP/1.0") or not parts[0].isalpha():
        raise BadRequestError("bad request line")
    headers: list[tuple[str, str]] = []
    for line in lines[1:]:
        name, sep, value = line.partition(":")
        if not sep or not name or name != name.strip() or " " in name or "\t" in name:
            raise BadRequestError("bad header line")
        if "\r" in value or "\n" in value:
            raise BadRequestError("bad header value")
        headers.append((name, value.strip()))
    return Head(parts[0].upper(), parts[1], parts[2], headers)


class Body:
    """The request body as the client framed it."""

    def __init__(self, head: Head, reader: asyncio.StreamReader) -> None:
        self.reader = reader
        encoding = head.header("transfer-encoding")
        length = head.header("content-length")
        if encoding is not None:
            if encoding.lower() != "chunked" or length is not None:
                raise BadRequestError("unsupported transfer encoding")
            self.chunked, self.length = True, 0
        elif length is not None:
            if not length.isdigit():
                raise BadRequestError("bad content-length")
            self.chunked, self.length = False, int(length)
        else:
            self.chunked, self.length = False, 0

    async def chunks(self) -> AsyncIterator[bytes]:
        if not self.chunked:
            remaining = self.length
            while remaining:
                data = await self.reader.read(min(PIPE_CHUNK, remaining))
                if not data:
                    raise BadRequestError("body ended early")
                remaining -= len(data)
                yield data
            return
        while True:
            size_line = (await self.reader.readuntil(b"\r\n"))[:-2]
            size_text = size_line.split(b";")[0].strip()
            try:
                size = int(size_text, 16)
            except ValueError as exc:
                raise BadRequestError("bad chunk size") from exc
            if size == 0:
                while (await self.reader.readuntil(b"\r\n")) != b"\r\n":
                    pass  # trailers, dropped
                return
            data = await self.reader.readexactly(size)
            if await self.reader.readexactly(2) != b"\r\n":
                raise BadRequestError("bad chunk end")
            yield data

    async def read_all(self, limit: int = MAX_INSPECTED_BODY) -> bytes:
        out = bytearray()
        async for chunk in self.chunks():
            out += chunk
            if len(out) > limit:
                raise BadRequestError("body too large to check")
        return bytes(out)


def error_response(status: int, message: str) -> bytes:
    return json_response(status, {"message": message})


def json_response(status: int, data: dict[str, Any]) -> bytes:
    body = json.dumps(data).encode()
    reason = {200: "OK", 400: "Bad Request", 403: "Forbidden", 404: "Not Found"}.get(
        status, "Error"
    )
    return (
        f"HTTP/1.1 {status} {reason}\r\nContent-Type: application/json\r\n"
        f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n"
    ).encode() + body


def forward_head(head: Head, target: str, body_length: int | None) -> bytes:
    """The request head for the daemon: hop headers replaced, one request only."""
    lines = [f"{head.method} {target} HTTP/1.1"]
    for name, value in head.headers:
        if name.lower() not in HOP_HEADERS and name.lower() != "upgrade":
            lines.append(f"{name}: {value}")
    if head.upgrade:
        lines += ["Connection: Upgrade", f"Upgrade: {head.header('upgrade')}"]
    else:
        lines.append("Connection: close")
    if body_length is None:
        lines.append("Transfer-Encoding: chunked")
    elif body_length or head.method in ("POST", "PUT"):
        lines.append(f"Content-Length: {body_length}")
    return ("\r\n".join(lines) + "\r\n\r\n").encode("latin-1")


async def pipe(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        while data := await reader.read(PIPE_CHUNK):
            writer.write(data)
            await writer.drain()
    except (ConnectionError, asyncio.IncompleteReadError):
        pass
    finally:
        with contextlib.suppress(Exception):
            if writer.can_write_eof():
                writer.write_eof()


async def send_body(body: Body, writer: asyncio.StreamWriter) -> None:
    """Stream a body the policy did not need, re-chunked for the daemon."""
    async for chunk in body.chunks():
        if body.chunked:
            writer.write(f"{len(chunk):x}\r\n".encode() + chunk + b"\r\n")
        else:
            writer.write(chunk)
        await writer.drain()
    if body.chunked:
        writer.write(b"0\r\n\r\n")
        await writer.drain()


def _is_hijack(status_line: bytes, response_head: bytes) -> bool:
    if b" 101 " in status_line + b" ":
        return True
    lowered = response_head.lower()
    return status_line.split(b" ")[1:2] == [b"200"] and any(
        f"content-type: {kind}".encode() in lowered for kind in RAW_STREAM_TYPES
    )


Opener = Callable[[], Awaitable[tuple[asyncio.StreamReader, asyncio.StreamWriter]]]


class Proxy:
    """Serves one runner's socket: decide with `policy`, forward through `open_daemon`."""

    def __init__(self, policy: Policy, open_daemon: Opener) -> None:
        self.policy = policy
        self.open_daemon = open_daemon

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            await self._handle(reader, writer)
        except (BadRequestError, asyncio.IncompleteReadError, asyncio.LimitOverrunError) as exc:
            with contextlib.suppress(Exception):
                writer.write(error_response(400, f"rorch docker proxy: {exc}"))
                await writer.drain()
        except ConnectionError:
            pass
        except Exception:  # one connection's fault must not stop the server
            log.exception("[%s] proxy connection failed", self.policy.runner.name)
        finally:
            with contextlib.suppress(Exception):
                writer.close()
                await writer.wait_closed()

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        head = parse_head(await read_head(reader))
        path, _, query = head.target.partition("?")
        prefix, bare = split_version(path)
        body = Body(head, reader)
        try:
            check_path(bare)
            inspected = await body.read_all() if self.policy.needs_body(head.method, bare) else None
            decision = await self.policy.decide(Request(head.method, bare, query, inspected))
            if decision.reply is not None:
                writer.write(json_response(200, decision.reply))
                await writer.drain()
                return
        except RefusedError as refused:
            log.info("[%s] refused %s %s: %s", self.policy.runner.name, head.method, bare, refused)
            writer.write(error_response(refused.status, refused.message))
            await writer.drain()
            return
        await self._forward(head, prefix, bare, query, body, inspected, decision, reader, writer)

    async def _forward(
        self,
        head: Head,
        prefix: str,
        path: str,
        query: str,
        body: Body,
        inspected: bytes | None,
        decision: Decision,
        client_reader: asyncio.StreamReader,
        client_writer: asyncio.StreamWriter,
    ) -> None:
        new_query = decision.query if decision.query is not None else query
        target = prefix + (decision.path or path) + (f"?{new_query}" if new_query else "")
        payload = decision.body if decision.body is not None else inspected
        daemon_reader, daemon_writer = await self.open_daemon()
        try:
            if payload is not None:
                daemon_writer.write(forward_head(head, target, len(payload)) + payload)
                sender: asyncio.Task[None] | None = None
            else:
                length = None if body.chunked else body.length
                daemon_writer.write(forward_head(head, target, length))
                sender = asyncio.create_task(send_body(body, daemon_writer))
            await daemon_writer.drain()
            response_head = await read_head(daemon_reader)
            client_writer.write(response_head)
            await client_writer.drain()
            status_line = response_head.split(b"\r\n", 1)[0]
            if _is_hijack(status_line, response_head):
                if sender is not None:
                    await sender
                await asyncio.gather(
                    pipe(daemon_reader, client_writer), pipe(client_reader, daemon_writer)
                )
            else:
                await asyncio.gather(
                    pipe(daemon_reader, client_writer), *([sender] if sender else [])
                )
        finally:
            with contextlib.suppress(Exception):
                daemon_writer.close()
                await daemon_writer.wait_closed()

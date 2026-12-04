# Copyright (c) 2026 Mechemsi. All rights reserved.
# Licensed under the MIT License. See LICENSE file in the project root.

import asyncio
import json
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from rorch.dockerproxy.daemon import Daemon
from rorch.dockerproxy.policy import OWNER_LABEL, Policy, Runner
from rorch.dockerproxy.server import Proxy

ME = "gh-runner-ci-aaaa1111"
OK = b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: 2\r\n\r\n{}"


class Lookups:
    async def inspect(self, kind: str, ref: str) -> dict[str, Any] | None:
        if ref == "mine":
            return {"Id": "a" * 64, "Config": {"Labels": {OWNER_LABEL: ME}}}
        return None

    async def create_volume(self, name: str, labels: dict[str, str]) -> bool:
        return True


Responder = Callable[[asyncio.StreamReader, asyncio.StreamWriter, bytearray], Awaitable[None]]


async def reply_ok(
    reader: asyncio.StreamReader, writer: asyncio.StreamWriter, seen: bytearray
) -> None:
    seen += await reader.readuntil(b"\r\n\r\n")
    length = [line for line in seen.split(b"\r\n") if line.lower().startswith(b"content-length:")]
    if length:
        seen += await reader.readexactly(int(length[-1].split(b":")[1]))
    elif b"transfer-encoding: chunked" in seen.lower():
        while not seen.endswith(b"0\r\n\r\n"):
            seen += await reader.read(4096)
    writer.write(OK)
    await writer.drain()
    # Keep reading, as the real daemon would not: anything more is a smuggled request.
    seen += await asyncio.wait_for(reader.read(), 0.3) if not reader.at_eof() else b""


async def run_case(
    tmp_path: Path, client_bytes: bytes, responder: Responder = reply_ok
) -> tuple[bytes, bytes]:
    seen = bytearray()

    async def daemon_handler(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            await responder(reader, writer, seen)
        except (TimeoutError, asyncio.IncompleteReadError):
            pass
        finally:
            writer.close()

    daemon_path, proxy_path = str(tmp_path / "d.sock"), str(tmp_path / "p.sock")
    daemon_server = await asyncio.start_unix_server(daemon_handler, path=daemon_path)
    runner = Runner(name=ME, socket_host_path=proxy_path)
    proxy = Proxy(Policy(runner, Lookups()), Daemon(daemon_path).open)
    proxy_server = await asyncio.start_unix_server(proxy.handle, path=proxy_path)
    reader, writer = await asyncio.open_unix_connection(proxy_path)
    writer.write(client_bytes)
    await writer.drain()
    response = await asyncio.wait_for(reader.read(), 5)
    writer.close()
    proxy_server.close()
    daemon_server.close()
    return response, bytes(seen)


def run(
    tmp_path: Path, client_bytes: bytes, responder: Responder = reply_ok
) -> tuple[bytes, bytes]:
    return asyncio.run(run_case(tmp_path, client_bytes, responder))


def test_forwards_an_allowed_call_as_a_single_request(tmp_path: Path) -> None:
    response, seen = run(tmp_path, b"GET /v1.47/_ping HTTP/1.1\r\nHost: docker\r\n\r\n")
    assert response == OK
    assert seen.startswith(b"GET /v1.47/_ping HTTP/1.1\r\n")
    assert b"Connection: close\r\n" in seen


def test_answers_a_refused_call_without_touching_the_daemon(tmp_path: Path) -> None:
    response, seen = run(tmp_path, b"POST /v1.47/plugins/pull HTTP/1.1\r\nHost: d\r\n\r\n")
    assert response.startswith(b"HTTP/1.1 403 Forbidden")
    assert b"not allowed for CI jobs" in response
    assert seen == b""


def test_drops_a_second_request_smuggled_behind_the_body(tmp_path: Path) -> None:
    smuggled = b"POST /v1.47/containers/x/exec HTTP/1.1\r\nHost: d\r\nContent-Length: 0\r\n\r\n"
    first = (
        b"POST /v1.47/images/create?fromImage=a HTTP/1.1\r\nHost: d\r\n"
        b"Content-Length: 4\r\n\r\nabcd"
    )
    _, seen = run(tmp_path, first + smuggled)
    assert seen.endswith(b"\r\n\r\nabcd")
    assert b"/exec" not in seen


def test_streams_chunked_bodies_intact(tmp_path: Path) -> None:
    request = (
        b"POST /v1.47/build HTTP/1.1\r\nHost: d\r\nTransfer-Encoding: chunked\r\n\r\n"
        b"3\r\nabc\r\n2\r\nde\r\n0\r\n\r\n"
    )
    response, seen = run(tmp_path, request)
    assert response == OK
    assert seen.endswith(b"3\r\nabc\r\n2\r\nde\r\n0\r\n\r\n")


def test_rewrites_a_create_body_with_the_owner_label(tmp_path: Path) -> None:
    body = json.dumps({"Image": "x"}).encode()
    request = (
        b"POST /v1.47/containers/create HTTP/1.1\r\nHost: d\r\nContent-Type: application/json\r\n"
        + f"Content-Length: {len(body)}\r\n\r\n".encode()
        + body
    )
    _, seen = run(tmp_path, request)
    head, _, sent = seen.partition(b"\r\n\r\n")
    assert json.loads(sent)["Labels"] == {OWNER_LABEL: ME}
    assert f"Content-Length: {len(sent)}".encode() in head


def test_refuses_conflicting_framing(tmp_path: Path) -> None:
    request = (
        b"POST /v1.47/build HTTP/1.1\r\nHost: d\r\nContent-Length: 3\r\n"
        b"Transfer-Encoding: chunked\r\n\r\n0\r\n\r\n"
    )
    response, seen = run(tmp_path, request)
    assert response.startswith(b"HTTP/1.1 400")
    assert seen == b""


def test_pipes_both_ways_after_a_protocol_switch(tmp_path: Path) -> None:
    async def hijack(
        reader: asyncio.StreamReader, writer: asyncio.StreamWriter, seen: bytearray
    ) -> None:
        seen += await reader.readuntil(b"\r\n\r\n")
        writer.write(b"HTTP/1.1 101 UPGRADED\r\nConnection: Upgrade\r\nUpgrade: tcp\r\n\r\n")
        await writer.drain()
        data = await reader.readexactly(5)
        seen += data
        writer.write(b"echo:" + data)
        await writer.drain()

    request = (
        b"POST /v1.47/containers/mine/attach?stream=1 HTTP/1.1\r\nHost: d\r\n"
        b"Connection: Upgrade\r\nUpgrade: tcp\r\n\r\nhello"
    )
    response, seen = run(tmp_path, request, hijack)
    assert response.endswith(b"\r\n\r\necho:hello")
    assert b"Connection: Upgrade\r\nUpgrade: tcp" in seen
    assert ("/containers/" + "a" * 64 + "/attach").encode() in seen

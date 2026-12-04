# Copyright (c) 2026 Mechemsi. All rights reserved.
# Licensed under the MIT License. See LICENSE file in the project root.

import io
import json
import urllib.error
import urllib.request
from email.message import Message
from types import SimpleNamespace
from typing import Any

import pytest

from rorch.registry import resolve_digest, split_reference

DIGEST = "sha256:" + "a" * 64


def test_split_reference() -> None:
    assert split_reference("ghcr.io/mechemsi/rorch-runner:1.7.0") == (
        "ghcr.io",
        "mechemsi/rorch-runner",
        "1.7.0",
    )
    assert split_reference("gh-runner:latest") is None
    assert split_reference("ghcr.io/o/r@" + DIGEST) is None


def test_resolves_through_an_anonymous_token(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []

    class Response(SimpleNamespace):
        def __enter__(self) -> "Response":
            return self

        def __exit__(self, *args: Any) -> None:
            return None

    def urlopen(request: Any, timeout: int) -> Response:
        url = request if isinstance(request, str) else request.full_url
        calls.append(url)
        if url.startswith("https://ghcr.io/token"):
            return Response(read=lambda: json.dumps({"token": "t"}).encode())
        if request.get_header("Authorization") != "Bearer t":
            headers = Message()
            headers["WWW-Authenticate"] = 'Bearer realm="https://ghcr.io/token",service="ghcr.io"'
            raise urllib.error.HTTPError(url, 401, "auth", headers, io.BytesIO())
        return Response(headers={"Docker-Content-Digest": DIGEST})

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    assert resolve_digest("ghcr.io/mechemsi/rorch-runner:1.7.0") == DIGEST
    assert calls[0] == "https://ghcr.io/v2/mechemsi/rorch-runner/manifests/1.7.0"
    assert calls[1].startswith("https://ghcr.io/token?service=ghcr.io")


def test_unreachable_registry_gives_none(monkeypatch: pytest.MonkeyPatch) -> None:
    def urlopen(request: Any, timeout: int) -> None:
        raise urllib.error.URLError("down")

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    assert resolve_digest("ghcr.io/o/r:1") is None

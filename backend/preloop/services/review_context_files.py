"""Read only administrator-selected Git blobs, even in large pinned trees."""

import base64
import hashlib
import json
import re
from types import MappingProxyType
from typing import Any

import httpx

from preloop.services.review_context import ContextSource
from preloop.services.review_context_sources import PreparedSource


async def selected_files(
    client: httpx.AsyncClient, source: ContextSource, token: str
) -> PreparedSource:
    """Follow immutable GitHub object IDs, refusing links and truncated trees."""
    pin = source.pin
    cache: dict[str, dict[str, Any]] = {}
    remaining = 8 * 1024 * 1024

    def oid(value: Any) -> str:
        if not isinstance(value, str) or not re.fullmatch("[a-f0-9]{40}", value):
            raise ValueError("Invalid source identity")
        return value

    async def get(kind: str, sha: str) -> dict[str, Any]:
        nonlocal remaining
        key = f"{kind}/{oid(sha)}"
        if key in cache:
            return cache[key]
        if len(cache) >= 48:
            raise ValueError("Too many source objects")
        url = f"https://api.github.com/repositories/{source.repository_identifier}/git/{key}"
        async with client.stream(
            "GET",
            url,
            headers={"Authorization": f"Bearer {token}"},
            follow_redirects=False,
        ) as response:
            if response.status_code != 200:
                raise ValueError("Dependency object unavailable")
            data = bytearray()
            async for chunk in response.aiter_bytes(65536):
                remaining -= len(chunk)
                if remaining < 0:
                    raise ValueError("Source object limit exceeded")
                data.extend(chunk)
        obj = json.loads(data)
        if not isinstance(obj, dict) or obj.get("sha") != sha:
            raise ValueError("Unexpected source identity")
        cache[key] = obj
        return obj

    root = oid((await get("commits", pin.commit))["tree"]["sha"])
    files = {}
    for path in pin.files:
        parts = path.split("/")
        current = root
        for index, part in enumerate(parts):
            tree = await get("trees", current)
            if tree.get("truncated") is not False:
                raise ValueError("Incomplete source tree")
            (entry,) = [item for item in tree["tree"] if item["path"] == part]
            leaf = index == len(parts) - 1
            if (entry["type"], entry["mode"]) not in (
                {("blob", "100644"), ("blob", "100755")}
                if leaf
                else {("tree", "040000")}
            ):
                raise ValueError("Unsupported dependency entry")
            current = oid(entry["sha"])
        blob = await get("blobs", current)
        if blob["encoding"] != "base64" or not 0 < blob["size"] <= 32768:
            raise ValueError("Unsupported dependency blob")
        body = base64.b64decode(blob["content"].replace("\n", ""), validate=True)
        if (
            len(body) != blob["size"]
            or hashlib.sha1(
                f"blob {len(body)}\0".encode() + body, usedforsecurity=False
            ).hexdigest()
            != current
            or b"\0" in body
            or body.startswith(b"version https://git-lfs.")
            or not body.decode().strip()
        ):
            raise ValueError("Invalid dependency text")
        files[path] = body
    return PreparedSource(pin.commit, root, MappingProxyType(files))

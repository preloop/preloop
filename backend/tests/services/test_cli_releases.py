"""Tests for the CLI release feed and its cache."""

import asyncio
from unittest.mock import AsyncMock

import httpx
import pytest

from preloop.services import cli_releases

_BINARIES = (
    "preloop-darwin-amd64",
    "preloop-darwin-arm64",
    "preloop-linux-amd64",
    "preloop-linux-arm64",
    "preloop-windows-amd64.exe",
    "preloop-windows-arm64.exe",
    "SHA256SUMS",
)


def release(tag: str, **fields: object) -> dict[str, object]:
    """Build a published CLI release with optional GitHub field overrides."""
    return {
        "tag_name": tag,
        "published_at": "2026-01-01T00:00:00Z",
        "prerelease": False,
        "draft": False,
        "assets": [{"name": name, "state": "uploaded"} for name in _BINARIES],
        **fields,
    }


@pytest.fixture
def github(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    """Isolate the cache and replace only the outbound HTTP request."""
    monkeypatch.setattr(cli_releases, "_expires_at", 0.0)
    monkeypatch.setattr(cli_releases, "_cached_version", "")
    get = AsyncMock()
    monkeypatch.setattr(httpx.AsyncClient, "get", get)
    return get


@pytest.mark.asyncio
async def test_newest_installable_stable_release(github: AsyncMock) -> None:
    """Skip unusable releases, compare numeric versions across pages and cache."""
    url = "https://api.github.com/repos/preloop/preloop/releases"
    request = httpx.Request("GET", url)
    github.side_effect = [
        httpx.Response(
            200,
            request=request,
            headers={"Link": f'<{url}?page=2>; rel="next"'},
            json=[
                release("v3.0.0", draft=True),
                release("v3.0.0", published_at=None),
                release("v3.0.0", prerelease=True),
                release("v3.0.0-rc.4"),
                release("3.0.0"),  # The CLI downloads from a v-prefixed tag.
                release("v3.0.0", assets=[{"name": "chart.tgz", "state": "uploaded"}]),
                release(
                    "v3.0.0",
                    assets=[
                        {
                            "name": name,
                            "state": "new" if name == "SHA256SUMS" else "uploaded",
                        }
                        for name in _BINARIES
                    ],
                ),
                release("v1.9.9"),
            ],
        ),
        httpx.Response(
            200, request=request, json=[release("v1.10.0"), release("v1.2.0")]
        ),
    ]

    assert await cli_releases.get_latest_cli_version() == "1.10.0"
    assert await cli_releases.get_latest_cli_version() == "1.10.0"
    assert [call.kwargs["params"]["page"] for call in github.await_args_list] == [1, 2]


@pytest.mark.asyncio
async def test_failed_refresh_returns_no_update_and_retries(
    github: AsyncMock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Discard expired results and briefly cache failures across concurrent checks."""
    now = 10_000.0
    monkeypatch.setattr(cli_releases, "monotonic", lambda: now)
    request = httpx.Request("GET", "https://api.github.com/")
    github.side_effect = [
        httpx.Response(200, request=request, json=[release("v1.0.2")]),
        httpx.Response(503, request=request),
        httpx.Response(200, request=request, json=[release("v1.0.3")]),
    ]
    assert await cli_releases.get_latest_cli_version() == "1.0.2"
    now += 3601
    assert await asyncio.gather(
        cli_releases.get_latest_cli_version(), cli_releases.get_latest_cli_version()
    ) == ["", ""]
    assert github.await_count == 2
    now += 61
    assert await cli_releases.get_latest_cli_version() == "1.0.3"


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [b"invalid json", b"{}", b"[]"])
async def test_unusable_feed_returns_no_update(github: AsyncMock, body: bytes) -> None:
    """Empty and malformed feeds leave the update target empty."""
    github.return_value = httpx.Response(
        200, content=body, request=httpx.Request("GET", "https://api.github.com/")
    )
    assert await cli_releases.get_latest_cli_version() == ""


def test_refresh_coalesces_requests_in_successive_event_loops(
    github: AsyncMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each loop can refresh an expired cache while a second caller waits."""

    async def get(*args: object, **kwargs: object) -> httpx.Response:
        await asyncio.sleep(0)  # Let the second caller join the in-flight refresh.
        return httpx.Response(
            200,
            json=[release("v1.0.2")],
            request=httpx.Request("GET", "https://api.github.com/"),
        )

    async def check_twice() -> list[str]:
        return await asyncio.gather(
            cli_releases.get_latest_cli_version(), cli_releases.get_latest_cli_version()
        )

    github.side_effect = get
    for _ in range(2):
        monkeypatch.setattr(cli_releases, "_expires_at", 0.0)
        assert asyncio.run(check_twice()) == ["1.0.2", "1.0.2"]
    assert github.await_count == 2

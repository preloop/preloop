"""Offline coverage for CLI release selection and cache failures."""

from unittest.mock import AsyncMock

import httpx
import pytest

from preloop.services import cli_releases

ASSETS = [
    {"name": name, "state": "uploaded", "size": 123}
    for name in (
        "preloop-darwin-arm64",
        "preloop-darwin-amd64",
        "preloop-linux-arm64",
        "preloop-linux-amd64",
        "preloop-windows-amd64.exe",
        "preloop-windows-arm64.exe",
        "SHA256SUMS",
    )
]


def release(tag: str, **fields: object) -> dict[str, object]:
    """Build a complete published release unless the case overrides a field."""
    return dict(
        {
            "tag_name": tag,
            "published_at": "2026-07-01T00:00:00Z",
            "draft": False,
            "prerelease": "-" in tag,
            "assets": ASSETS,
        },
        **fields,
    )


@pytest.fixture(autouse=True)
def empty_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    """Start each case with a cold catalog."""
    monkeypatch.setattr(cli_releases, "_expires_at", 0)
    monkeypatch.setattr(cli_releases, "_catalog", ())


@pytest.mark.asyncio
async def test_select_from_published_assets(monkeypatch: pytest.MonkeyPatch) -> None:
    """Legacy clients get stable, explicit selections share one verified catalog."""
    request = httpx.Request("GET", "https://api.github.com")
    page_one = [
        release("v9.0.0", draft=True),
        release("v8.0.0", published_at=None),
        release("v7.0.0", assets=ASSETS[1:]),
        release("v6.0.0", assets=ASSETS[:-1]),
        release("v5.0.0", assets=[*ASSETS[:-1], {**ASSETS[-1], "size": 0}]),
        release("v4.0.0", assets=[*ASSETS[:-1], {**ASSETS[-1], "state": "starter"}]),
        release("v1.1.0-rc.5", prerelease=False),
        release("v1.0.4", prerelease=True),
        release("vwrong"),
        release("1.2.3"),
        release("v0.16.0"),
    ]
    get = AsyncMock(
        side_effect=[
            httpx.Response(
                200,
                json=page_one,
                headers={"link": '<https://api.github.com/?page=2>; rel="next"'},
                request=request,
            ),
            httpx.Response(200, json=[release("v1.0.2")], request=request),
        ]
    )
    monkeypatch.setattr(httpx.AsyncClient, "get", get)
    assert await cli_releases.cli_release_version() == "1.0.2"
    assert await cli_releases.cli_release_version(pre=True) == "1.1.0-rc.5"
    assert await cli_releases.cli_release_version(version="v1.1.0-rc.5") == "1.1.0-rc.5"
    assert await cli_releases.cli_release_version(version="1.0.4") == "1.0.4"
    assert await cli_releases.cli_release_version(version="1.1.0-rc.4") == ""
    assert get.await_count == 2


@pytest.mark.asyncio
async def test_lookup_failure_offers_no_update(monkeypatch: pytest.MonkeyPatch) -> None:
    """GitHub outages back off without substituting an unverified server build."""
    get = AsyncMock(side_effect=httpx.ConnectError("unavailable"))
    monkeypatch.setattr(httpx.AsyncClient, "get", get)
    assert await cli_releases.cli_release_version() == ""
    assert await cli_releases.cli_release_version(pre=True) == ""
    get.assert_awaited_once()


@pytest.mark.asyncio
async def test_malformed_records_do_not_hide_complete_release(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Skip malformed records without turning a valid release page into a 500."""
    page = [
        None,
        release("v4.0.0", tag_name=None),
        release("v4.0.0", assets=None),
        release("v4.0.0", assets=[None]),
        release("v4.0.0", assets=[*ASSETS, {"state": "uploaded", "size": 100}]),
        release("v4.0.0", assets=[*ASSETS[:-1], {**ASSETS[-1], "size": "123"}]),
        release("v1.0.2"),
    ]
    response = httpx.Response(
        200, json=page, request=httpx.Request("GET", "https://api.github.com")
    )
    monkeypatch.setattr(httpx.AsyncClient, "get", AsyncMock(return_value=response))
    assert await cli_releases.cli_release_version() == "1.0.2"

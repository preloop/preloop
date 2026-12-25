"""Response storage evidence must come from the outbound payload."""

from typing import Any

import pytest

from preloop.services.upstream_request_summary import (
    public_upstream_summary,
    summarize_upstream_request,
)


@pytest.mark.parametrize("store", [True, False])
def test_storage_flag_survives_projection(store: bool) -> None:
    body = {"store": store, "extra_body": {"store": not store}, "input": "private"}
    summary = summarize_upstream_request(body)
    assert summary["store"] is store
    public = public_upstream_summary(summary)
    assert public and public["store"] is store
    assert "private" not in str(public)


@pytest.mark.parametrize("store", [None, "false", 0, 1, {"value": False}])
def test_untrusted_or_missing_storage_flag_is_unknown(store: Any) -> None:
    body = {"model": "example", "store": store}
    assert "store" not in summarize_upstream_request(body)
    assert "store" not in (public_upstream_summary(body) or {})
    assert "store" not in summarize_upstream_request({"extra_body": {"store": False}})


def test_export_rejects_malformed_private_review_metadata() -> None:
    from preloop.services.gateway_usage_export import gateway_usage_csv

    row = {
        "gateway_request_id": "private text",
        "credential_reference": "sk-private",
        "private_review": "true",
        "transport_attempts": "private",
        "upstream_parameters": {"store": "private", "messages": ["private"]},
    }
    exported = gateway_usage_csv([row]).splitlines()[1]
    assert "private" not in exported
    assert "true" not in exported
    assert "store" not in exported

"""What the credential pass removes from a report, what it keeps, and its cost."""

import copy
import json
import secrets
import string
import time
from collections.abc import Callable
from typing import Any
from uuid import uuid4

import jwt
import pytest
from starlette.datastructures import Headers

from preloop.utils import credential_scrubbing
from preloop.utils.credential_scrubbing import (
    FILTERED,
    WITHHELD,
    scrub_credentials,
)
from preloop.utils.sentry_filters import (
    event_scrubber,
    sentry_before_send,
    sentry_before_send_transaction,
)
from tests.endpoints.test_error_reports_hold_no_sign_in import assert_absent
from tests.services.test_contribution_boundaries import Reports

_LETTERS = string.ascii_letters + string.digits


def _forty() -> str:
    return "".join(secrets.choice(_LETTERS) for _ in range(40))


ISSUED: dict[str, Callable[[], str]] = {
    "session": lambda: jwt.encode({"sub": str(uuid4())}, "s" * 32, algorithm="HS256"),
    "api_key": _forty,
    "opaque": lambda: secrets.token_urlsafe(32),
    **{
        prefix: lambda prefix=prefix: f"{prefix}_{secrets.token_urlsafe(32)}"
        for prefix in ("agt", "ci", "cod", "deploy", "enro", "flow", "otel", "whsec")
    },
}


def _report(**local: Any) -> str:
    """Return the report of a failure in a frame with these variables."""
    reports = Reports(before_send=sentry_before_send, event_scrubber=event_scrubber())

    def fails(held: Any) -> None:
        raise RuntimeError("anything")

    try:
        fails(local)
    except RuntimeError as exc:
        reports.error(exc)
    return reports.text()


@pytest.mark.parametrize("kind", ISSUED)
def test_an_issued_credential_is_removed_under_any_name(kind: str) -> None:
    """The shape is enough: no name announces the value here."""
    value = ISSUED[kind]()
    sent = _report(
        plain=value,
        key={value: 1},
        raw=value.encode(),
        text=f"while handling {value}, stopped",
        deep={"a": {"b": {"c": {"d": {"e": {"f": value}}}}}},
    )
    assert "while handling" in sent and "stopped" in sent
    assert_absent(value, sent)


@pytest.mark.parametrize(
    "name",
    ["Authorization", "Cookie", "Set-Cookie", "Proxy-Authorization", "X-Api-Key"]
    + ["x-goog-api-key", "api-key", "X-Runner-Token", "X-Gitlab-Token"]
    + ["X-Preloop-Item-Token", "x-preloop-view-token", "X-Preloop-Execution"]
    + ["x-preloop-upstream-secret", "X-Contribution-Secret", "X-Console-Review"],
)
def test_a_credential_header_is_removed_in_every_form(name: str) -> None:
    """Frameworks keep headers as pairs, mappings, objects and text."""
    # A value an operator chose: nothing about its shape says credential.
    value = "correct-horse-battery-7-staple"
    lower = name.lower()
    raw = (lower.encode(), value.encode())
    for held in (
        [raw],
        raw,
        {lower: value},
        {name.replace("-", "_"): value},
        Headers(raw=[raw]),
        f"{name}: {value}",
        json.dumps({name: value}),
        json.dumps({"body": json.dumps({name: value}), "it's": 1}),
        {"deep": {"er": {"and": {"on": {"to": {name: value}}}}}},
    ):
        assert_absent(value, _report(held=held))


def test_a_value_seen_in_a_header_is_removed_everywhere() -> None:
    """A copy under a name that says nothing goes with the header."""
    value = "correct-horse-battery-7-staple"
    sent = _report(
        authorization=f"Bearer {value}", copy=value, note=f"tried {value} twice"
    )
    assert "tried" in sent and "twice" in sent
    assert_absent(value, sent)


def test_every_section_of_a_report_is_searched() -> None:
    """Request data, breadcrumbs, extra context, tags, messages and spans."""
    value = secrets.token_urlsafe(32)
    event = {
        "message": f"failed for {value}",
        "logentry": {"message": "failed for %s", "params": [value]},
        "request": {"data": {"note": value}, "cookies": {"a": value}, "env": [value]},
        "breadcrumbs": {"values": [{"message": f"GET /{value}", "data": {"q": value}}]},
        "extra": {"anything": [{"at": (value,)}]},
        "contexts": {"job": {"argument": value}},
        "tags": {"who": value},
        "exception": {"values": [{"type": "KeyError", "value": repr(value)}]},
        "spans": [{"description": f"GET /{value}", "data": {"q": value}}],
    }
    for scrub in (sentry_before_send, sentry_before_send_transaction):
        assert_absent(value, json.dumps(scrub(copy.deepcopy(event), {})))


@pytest.mark.parametrize("kind", ISSUED)
def test_a_value_cut_at_the_length_limit_is_removed(kind: str) -> None:
    """The start of a credential is a part of it."""
    value = ISSUED[kind]()
    for kept in range(16, len(value), 3):
        event = {"extra": {"line": "x " * 20 + value[:kept] + "..."}}
        assert_absent(value, json.dumps(scrub_credentials(event)))


def test_what_debugging_needs_stays() -> None:
    """Identifiers, hashes, names, counts and source lines are untouched."""
    kept = {
        "account_id": str(uuid4()),
        "trace_id": uuid4().hex,
        "digest": "sha256:" + secrets.token_hex(32),
        "completion": "chatcmpl-AbC1dEf2GhI3jKl4MnO5pQr6StU7v",
        "name": "ManagedAgentModelBindingSyncRequest",
        "test": "test_no_frame_on_the_way_to_github_holds_a_secret",
        "path": "/srv/app/backend/preloop/services/flow_orchestrator.py",
        "when": "2026-12-28T10:38:02.123456+00:00",
        "header": "Content-Security-Policy-Report-Only: default-src",
        "token": "None",
        "total_tokens": 1234,
        "next_token": "<Token object at 0x10a2b3c4d>",
        "text": "Bearer authentication is required for basic access",
        "context_line": 'headers={"Authorization": f"Bearer {token}"},',
        "pre_context": ["token = credentials.token", "cookie: str = ''"],
        "sql": "SELECT api_key.id FROM api_key WHERE api_key.key_hash = %(h)s",
        "none": None,
    }
    before = copy.deepcopy(kept)
    assert scrub_credentials({"extra": kept})["extra"] == before


def test_live_objects_of_the_application_are_not_changed() -> None:
    """A report refers to objects a request still uses."""
    value = secrets.token_urlsafe(32)
    live = {"headers": [("cookie", value)], "note": value}
    before = copy.deepcopy(live)
    event = scrub_credentials({"extra": {"live": live}})
    assert live == before
    assert_absent(value, json.dumps(event))


def test_what_lies_past_a_bound_is_withheld(monkeypatch: pytest.MonkeyPatch) -> None:
    """Nothing is passed on unread, and the walk ends on a cycle."""
    value = secrets.token_urlsafe(32)
    deep: Any = {"note": "correct-horse", "value": value}
    for _ in range(credential_scrubbing.MAX_DEPTH):
        deep = {"in": deep}
    cycle: dict[str, Any] = {}
    cycle["self"] = cycle
    sent = json.dumps(scrub_credentials({"extra": {"deep": deep, "cycle": cycle}}))
    assert WITHHELD in sent and "correct-horse" not in sent
    assert_absent(value, sent)

    monkeypatch.setattr(credential_scrubbing, "MAX_ITEMS", 50)
    wide = {"message": "why", "extra": {"many": [f"n{i}" for i in range(500)]}}
    event = scrub_credentials({**wide, "level": "error"})
    assert event["message"] == "why" and event["level"] == "error"
    assert len(event["extra"]["many"]) <= 51

    monkeypatch.setattr(credential_scrubbing, "MAX_CHARACTERS", 1000)
    event = scrub_credentials({"message": "why", "extra": {"text": "a b " * 500}})
    assert event == {"message": "why", "extra": {"text": WITHHELD}}


def _large_event() -> dict[str, Any]:
    """Build an event above the megabyte a tracker accepts."""
    local = {
        f"variable_{i}": {"id": str(uuid4()), "text": "some words of a prompt " * 8}
        for i in range(30)
    }
    frames = [
        {"function": f"call_{i}", "vars": {**local, "token": secrets.token_urlsafe(32)}}
        for i in range(150)
    ]
    return {"exception": {"values": [{"stacktrace": {"frames": frames}}]}}


def test_the_cost_of_a_large_event_is_bounded() -> None:
    """A report over a megabyte takes well under a second of CPU time."""
    event = _large_event()
    size = len(json.dumps(event))
    assert size > 1_000_000
    started = time.process_time()
    scrub_credentials(event)
    spent = time.process_time() - started
    print(f"{size / 1e6:.1f} MB scrubbed in {spent * 1000:.0f} ms")
    # Generous for a slow, busy runner; a quadratic pass would take minutes.
    assert spent < 3
    assert FILTERED in json.dumps(event)


@pytest.mark.parametrize(
    "text",
    ["a" * 500_000, "x-" * 250_000, "Aa1" * 170_000, "token=" * 80_000]
    + ["'token':'" * 50_000, "eyJ" * 170_000, "Bearer " * 70_000, "\\'" * 250_000]
    + ["preloop_" * 60_000, "-flow_" * 80_000, "x-api-key='" * 45_000]
    + ["authorization:" * 35_000, "cookie: " * 60_000, "api-key" * 70_000],
)
def test_no_text_makes_the_pass_slow(text: str) -> None:
    """Long repetitive text costs about as much as any other."""
    started = time.process_time()
    scrub_credentials({"message": text})
    assert time.process_time() - started < 5

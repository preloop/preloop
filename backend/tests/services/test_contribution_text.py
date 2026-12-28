"""What may be public, what never is, and what only the person can decide."""

import pytest
from preloop.services.contribution_text import blocked, flagged

TOKEN = "ghp_" + "a1B2c3D4e5F6g7H8i9J0" * 2
USEFUL = """\
## What is missing

Flows cannot be exported.

- Open `Flows` and pick one
- There is no **Export** button

1. See backend/preloop/services/flow_export.py and `preloop.services.flows`
2. Compare README.md, foo.test.ts and version 1.10.2

```python
def export(flow: str) -> dict:
    return {"name": flow, "enabled": True}
```

Related: #123, https://github.com/preloop/preloop/issues/12 and
[the guide](https://docs.preloop.ai/guide/flows/creating-flows#export).
"""


def test_a_useful_request_passes_as_it_is() -> None:
    """Headings, lists, code and repository paths are what an issue needs."""
    assert blocked(USEFUL) == []


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        (f"It fails with {TOKEN}", "A key, token or password"),
        ("password: hunter2", "A key, token or password"),
        (f"https://docs.preloop.ai/guide#{TOKEN}", "A key, token or password"),
        (
            "-----BEGIN PRIVATE KEY-----\nabc\n-----END PRIVATE KEY-----",
            "A key, token or password",
        ),
        ("See https://wiki.example.net/plan", "A link outside"),
        ("See https://github.com/preloop/preloop-private/issues/1", "A link outside"),
        ("See https://github.com/preloop/preloop@evil.example", "A link outside"),
        ("See https://github.com/preloop/preloop?x=1", "A link outside"),
        ("See http://docs.preloop.ai/guide", "A link outside"),
        ("https://github.com/preloop/preloop/../../other/project", "A link outside"),
        ("[a](https://docs.preloop.ai/../x)", "A link outside"),
        ("Go to https://github.com/preloop/preloop/..", "A link outside"),
        ("[here](//evil.example/x)", "A link outside"),
        ("[here](javascript:alert)", "A link outside"),
        ("[x]: /relative/path", "A link outside"),
        ("Fixes other/project#12", "A link outside"),
        ("ssh to build-1.corp.example", "A host name"),
        ("db/main.internal.example fails", "A host name"),
        ("ｄｂ.internal.example fails", "A host name"),
        ("Reach 10.20.0.7 first", "A network address"),
        ("On localhost it works", "A network address"),
        ("Address fd00:1:2:3:4:5:6:7", "A network address"),
        ("/Users/jane/work", "A path on a private machine"),
        ("Account 0f8fad5b-d9cb-469f-a165-70867728950e", "An identifier"),
        ("Order 1234567890", "An identifier"),
        ("Thanks @jane", "A mention or an email address"),
        ("Mail jane.doe@example.com", "A mention or an email address"),
        ("<img src=x>", "HTML"),
        ("<!-- hidden -->", "HTML"),
        ("&#64;jane", "HTML"),
        ("![shot](https://docs.preloop.ai/a.png)", "An image"),
        ("Zero\u200bwidth", "A hidden character"),
        ("Right\u202eto left", "A hidden character"),
    ],
)
def test_private_and_active_text_is_blocked(text: str, kind: str) -> None:
    """Each of these stops the text, also inside an otherwise useful request."""
    for candidate in (text, f"{USEFUL}\n{text}"):
        assert any(item.kind.startswith(kind) for item in blocked(candidate)), text


def test_a_blocked_secret_is_never_repeated() -> None:
    """The finding says what it is, not what it reads."""
    assert all(TOKEN not in item.text for item in blocked(f"Use {TOKEN}"))


def test_names_are_flagged_as_whole_words_in_any_case() -> None:
    """The person decides about names. Common words are not names."""
    names = {
        "Example Corp": "Your organization",
        "Jane Doe": "Your name",
        "payments-api": "A repository or project in your account",
        "Review": "A flow in your account",
        "Preloop": "A server in your account",
        "ab": "A tracker in your account",
    }
    text = "EXAMPLE CORP wants reviews of payments-api in Preloop, ab."
    assert [(f.text, f.kind) for f in flagged(text, names)] == [
        ("Example Corp", "Your organization"),
        ("payments-api", "A repository or project in your account"),
    ]

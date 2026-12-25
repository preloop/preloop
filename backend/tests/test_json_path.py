"""The one dotted-path walk behind dedupe, delivery ids and inputs (#1415)."""

from preloop.services.flow_trigger_service import FlowTriggerService
from preloop.utils.json_path import resolve_json_path


def test_resolve_json_path_shapes() -> None:
    """protects=dict keys, list indexes, misses and non-container steps;
    fails_when=a numeric segment does not index a list, or a miss or a
    scalar step returns anything but None; no_claim=none beyond protects."""
    payload = {"a": {"b": [{"c": 1}]}, "s": "text"}
    assert resolve_json_path(payload, "a.b.0.c") == 1
    assert resolve_json_path(payload, "a.b.1.c") is None
    assert resolve_json_path(payload, "a.b.x") is None
    assert resolve_json_path(payload, "s.x") is None
    assert resolve_json_path(payload, "missing") is None


def test_trigger_service_uses_the_shared_walk() -> None:
    """protects=dedupe_path, delivery_id_path and inputs share one walk;
    fails_when=the trigger service keeps a diverging copy; no_claim=the
    signer and inputs resolver are covered by their own tests."""
    payload = {"attachments": [{"title_link": "https://example.com/1"}]}
    assert FlowTriggerService._resolve_json_path(
        payload, "attachments.0.title_link"
    ) == resolve_json_path(payload, "attachments.0.title_link")

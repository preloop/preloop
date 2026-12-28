"""Additional controller evidence gate for analysis and primary review results."""

from typing import Any

from preloop.models import models
from preloop.schemas.ci_execution import EventReviewBinding
from preloop.services.flow_result_schema import validate_result_document
from preloop.services.review_integrity import STATUS_VERIFIED, evaluate

from .authority import Authority
from .runtime import Receipt, verify


def check_result(
    authority: Authority,
    receipt: Receipt,
    seal: bytes,
    key: bytes,
    *,
    flow: models.Flow,
    document: dict[str, Any],
    diff: dict[str, Any] | None = None,
    inspection: dict[str, Any] | None = None,
) -> EventReviewBinding | None:
    """Return only the original primary destination, or none for manual analysis.

    The caller supplies the original controller diff and inspection summary
    and must repeat this check at publication and refinalization. Normal
    terminal, schema, budget and publisher checks still apply.
    """
    verify(authority, receipt, seal, key)
    policy = authority.binding.policy
    event = authority.binding.event
    if (
        flow.id != policy.flow_id
        or flow.account_id != policy.account_id
        or flow.config_revision != policy.flow_revision
        or flow.ai_model_id != policy.route.model_id
    ):
        raise PermissionError("Flow or model changed. Renew repository approval.")
    schema: Any = flow.result_schema
    if schema and not validate_result_document(document, schema)["valid"]:
        raise ValueError("The original flow result schema must be satisfied")
    if event is None:
        return None
    if (
        not schema
        or not flow.validate_result
        or not diff
        or not inspection
        or not inspection.get("diff_commands")
        or evaluate(
            flow,
            result=document,
            binding=event.model_dump(mode="json"),
            diff=diff,
            inspection=inspection,
            require_head=True,
        )["status"]
        != STATUS_VERIFIED
    ):
        raise ValueError("Inspect the primary change and report its exact head")
    return event

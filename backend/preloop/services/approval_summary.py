"""Generate short user-facing summaries for approval requests."""

from __future__ import annotations

import asyncio
import copy
import json
import logging
from typing import Any, Optional
from uuid import UUID

from sqlalchemy.orm import Session

from preloop.api.loop_safety import run_db_off_loop
from preloop.models.crud.ai_model import ai_model as crud_ai_model
from preloop.models.models.ai_model import AIModel
from preloop.models.schemas.approval_request import is_question_tool
from preloop.services.litellm_routing import to_litellm_model
from preloop.services.model_credentials import (
    build_aux_kwargs,
    call_with_default_model_fallback,
    check_reasoning_model_empty_content,
)
from preloop.services.outbound import model_call
from preloop.utils.redaction import omit_generated_username, redact_dict
from preloop.utils.reserved_arguments import RESERVED_ARGUMENTS
from preloop.utils.visible_text import visible_text

logger = logging.getLogger(__name__)

SUMMARY_TIMEOUT_SECONDS = 10.0
# Per-attempt budget so the primary and the fallback each get a share of the
# overall SUMMARY_TIMEOUT_SECONDS deadline.
#
# Sizing (2026-08-06 prod evidence): short non-reasoning completions through
# an account-scoped OpenRouter config show p50 2.17s / p90 4.25s / p95 5.10s.
# The previous 2.5s per-attempt budget sat below the median-to-p90 band, so a
# healthy primary model timed out on most calls and every summary rode the
# system-default fallback. 5s per attempt covers ~p95 of a working provider;
# anything slower is genuinely degraded and should fall back.
SUMMARY_ATTEMPT_TIMEOUT_SECONDS = SUMMARY_TIMEOUT_SECONDS / 2
SUMMARY_MAX_TOKENS = 150
SUMMARY_MAX_CHARS = 400
SUMMARY_ARG_MAX_CHARS = 80


def _ask_user_question(
    tool_name: str,
    tool_args: Optional[dict[str, Any]],
    rule_context: Optional[dict[str, Any]],
) -> Optional[str]:
    """Return ask_user question text when present."""
    if not isinstance(tool_args, dict) or not is_question_tool(
        tool_name, tool_args, rule_context
    ):
        return None
    question = tool_args.get("question")
    if isinstance(question, str) and question.strip():
        return question.strip()
    return None


def _to_litellm_model(model: AIModel) -> str:
    return to_litellm_model(model)


def _compact_args(tool_args: dict[str, Any]) -> dict[str, Any]:
    """Shrink redacted args for the summarizer prompt."""
    compact: dict[str, Any] = {}
    for key, value in tool_args.items():
        if key in RESERVED_ARGUMENTS:
            continue
        if key in {"content", "body", "message", "prompt", "files"}:
            text = str(value)
            compact[key] = text[:200] + ("..." if len(text) > 200 else "")
            continue
        if isinstance(value, str) and len(value) > 300:
            compact[key] = value[:297] + "..."
        elif isinstance(value, (dict, list)):
            serialized = json.dumps(value, default=str)
            if len(serialized) > 400:
                compact[key] = serialized[:397] + "..."
            else:
                compact[key] = value
        else:
            compact[key] = value
    return compact


def _call_summary_model(
    model: AIModel,
    creds_kwargs: dict[str, Any],
    *,
    tool_name: str,
    tool_args: dict[str, Any],
    agent_reasoning: Optional[str],
    managed_agent_name: Optional[str],
) -> str:
    """Synchronous litellm completion for a short approval ask."""
    import litellm

    context = {
        "tool_name": tool_name,
        "agent_name": managed_agent_name,
        "agent_reasoning": (agent_reasoning or "")[:500] or None,
        "tool_args": _compact_args(omit_generated_username(tool_args)),
    }
    from preloop.services.mcp_catalog import amount_phrases

    money = amount_phrases(tool_name, tool_args)
    if money:
        # Amounts are in the smallest currency unit; say both, as the rule
        # author does, so 8000 is not read as eight thousand.
        context["amounts"] = [phrase for _, phrase in money]
    call_site_kwargs: dict[str, Any] = {
        "model": _to_litellm_model(model),
        "messages": [
            {
                "role": "system",
                "content": (
                    "You write the primary question shown to a human when an AI "
                    "agent needs approval to run a tool. Reply with 1-2 short "
                    "imperative sentences only (no markdown, no JSON, no quotes). "
                    "Example: Allow the coding agent to force-push branch feature/x "
                    "on repo acme/api?\n"
                    "Rules: describe the concrete action and key arguments; do not "
                    "invent permissions or side effects; never include secrets, "
                    "tokens, or raw JSON dumps; stay under 280 characters."
                ),
            },
            {
                "role": "user",
                "content": json.dumps(context, ensure_ascii=False, default=str),
            },
        ],
        "temperature": 0.1,
        "max_tokens": SUMMARY_MAX_TOKENS,
    }
    kwargs = build_aux_kwargs(model, creds_kwargs, call_site_kwargs=call_site_kwargs)

    # Cancellation drains a worker that still owns the caller's Session.
    # Bound provider I/O as well as the coroutine deadline.
    kwargs["timeout"] = SUMMARY_ATTEMPT_TIMEOUT_SECONDS
    kwargs["num_retries"] = 0
    response = model_call(litellm.completion, **kwargs)
    check_reasoning_model_empty_content(response)
    choice = response.choices[0]
    if getattr(choice, "finish_reason", None) == "length":
        # Cut off at max_tokens (reasoning models spend the budget thinking).
        # What is left is a fragment, often the tail of an argument value.
        raise ValueError("approval summary truncated at max_tokens")
    text = (choice.message.content or "").strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[-1]
        text = text.rsplit("```", 1)[0].strip()
    # Drop accidental surrounding quotes
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'":
        text = text[1:-1].strip()
    if len(text) > SUMMARY_MAX_CHARS:
        text = text[: SUMMARY_MAX_CHARS - 1].rstrip() + "…"
    if _is_argument_fragment(text, tool_args):
        raise ValueError("approval summary is a fragment, not a sentence")
    return text


def _is_argument_fragment(text: str, tool_args: dict[str, Any]) -> bool:
    """True when the text is a lone piece of an argument value.

    A summary such as ``sandbox.examp`` (the middle of an identifier
    argument) is what a cut-off completion leaves behind. A one-word ask
    or a summary in a language written without spaces is kept: only a
    single token that also appears inside the arguments is rejected.
    """
    token = text.strip().strip(".?!")
    if not token or any(ch.isspace() for ch in token):
        return False
    serialized = json.dumps(tool_args, ensure_ascii=False, default=str)
    return token in serialized


def _flatten_one_level(args: dict[str, Any]) -> dict[str, Any]:
    """Lift the scalar fields of nested objects to the top level.

    A generic tool nests the operation's own arguments under one key
    (``parameters``); once the operation is named, those fields are what a
    person reads, so they are shown without the wrapper.
    """
    flat: dict[str, Any] = {}
    for key, value in args.items():
        if isinstance(value, dict) and all(
            not isinstance(inner, (dict, list)) for inner in value.values()
        ):
            for inner_key, inner in value.items():
                flat.setdefault(inner_key, inner)
        else:
            flat[key] = value
    return flat


def fallback_approval_summary(
    tool_name: str,
    tool_args: Optional[dict[str, Any]] = None,
    rule_context: Optional[dict[str, Any]] = None,
) -> str:
    """Deterministic ask used when no model summary is available.

    Built from the tool name and redacted top-level arguments so receivers
    (the webhook ``summary`` field) always get a sentence, never null.
    """
    question = _ask_user_question(tool_name, tool_args, rule_context)
    if question:
        return question[:SUMMARY_MAX_CHARS]
    from preloop.services.mcp_catalog import action_phrase, amount_phrases

    money = amount_phrases(tool_name, dict(tool_args or {}))
    shown_args = copy.deepcopy(dict(tool_args or {}))
    action = action_phrase(tool_name, shown_args)
    if action:
        # The operation is said in words, so its id is not repeated, and
        # the operation's own parameters read as top-level arguments.
        shown_args.pop(action[0], None)
    for path, _ in money:
        *parents, last = path.split(".")
        node: Any = shown_args
        for part in parents:
            node = node.get(part) if isinstance(node, dict) else None
        if isinstance(node, dict):
            node.pop(last, None)
    parts = [phrase for _, phrase in money]
    null_keys = []
    shown = redact_dict(shown_args)
    if action:
        shown = _flatten_one_level(shown)
    for key, value in shown.items():
        if not isinstance(key, str) or key in RESERVED_ARGUMENTS:
            continue
        if value is None:
            null_keys.append(key)
            continue
        if isinstance(value, (dict, list)):
            if not value:
                continue
            # Inspect only the preview plus one character to detect omissions.
            serialized = json.dumps(value, ensure_ascii=False, default=str)
            value = visible_text(serialized[: SUMMARY_ARG_MAX_CHARS + 1])
        text = str(value)
        if len(text) > SUMMARY_ARG_MAX_CHARS:
            text = text[: SUMMARY_ARG_MAX_CHARS - 1] + "…"
        parts.append(f"{key}={text}")
    ask = f"Allow {tool_name}"
    joiner = " with "
    if action:
        _, label, server = action
        ask = f"Allow {label} on {server}"
        joiner = ": "
    if parts:
        ask += joiner + ", ".join(parts)
        if null_keys:
            ask += f" (null: {', '.join(null_keys)})"
    elif null_keys:
        ask += joiner + ", ".join(f"{key}=null" for key in null_keys)
    ask += "?"
    if len(ask) > SUMMARY_MAX_CHARS:
        ask = ask[: SUMMARY_MAX_CHARS - 1].rstrip() + "…"
    return ask


async def generate_approval_summary(
    db: Session,
    *,
    account_id: str,
    api_key_id: UUID | None = None,
    tool_name: str,
    tool_args: Optional[dict[str, Any]] = None,
    agent_reasoning: Optional[str] = None,
    managed_agent_name: Optional[str] = None,
    rule_context: Optional[dict[str, Any]] = None,
) -> Optional[str]:
    """Produce a user-facing approval ask, or None when unavailable.

    Prefer the ask_user question when present. Otherwise call the account's
    default (or system) LLM with a short timeout. Returns ``None`` when no
    summary is available (no default model, timeout, empty or rejected
    output); callers are expected to apply :func:`fallback_approval_summary`
    so a stored request never keeps a null summary.
    """
    args = tool_args or {}
    question = _ask_user_question(tool_name, args, rule_context)
    if question:
        return question[:SUMMARY_MAX_CHARS]

    # Numbers with no declared unit must stay attached to their argument name.
    # This includes nested provider arguments encoded as JSON strings.
    if any(ch.isnumeric() for ch in json.dumps(args, ensure_ascii=False, default=str)):
        return fallback_approval_summary(tool_name, args, rule_context)

    try:
        # Approval notifications can include tool arguments and agent reasoning.
        # A strict run must never send those to the account or system default.
        if api_key_id is not None:
            from preloop.models.crud import crud_api_key

            def permits_summary() -> bool:
                key = crud_api_key.get(db, id=api_key_id, account_id=str(account_id))
                if key is None:
                    return False
                context = key.context_data
                return context is None or (
                    isinstance(context, dict) and "zdr_route" not in context
                )

            if not await run_db_off_loop(permits_summary):
                return fallback_approval_summary(tool_name, args, rule_context)
        model = await run_db_off_loop(
            lambda: crud_ai_model.get_default_active_model(
                db, account_id=str(account_id), model_kind="llm"
            )
        )
    except Exception as exc:
        logger.warning(
            "Could not resolve default model for approval summary: %s",
            type(exc).__name__,
        )
        return None

    if model is None:
        logger.info(
            "No default LLM for account %s; approval summary will use the "
            "deterministic fallback",
            account_id,
        )
        return None

    redacted_args = redact_dict(dict(args))

    def _call(model_to_use: AIModel, creds: dict[str, Any]) -> str:
        return _call_summary_model(
            model_to_use,
            creds,
            tool_name=tool_name,
            tool_args=redacted_args,
            agent_reasoning=agent_reasoning,
            managed_agent_name=managed_agent_name,
        )

    try:
        summary = await asyncio.wait_for(
            call_with_default_model_fallback(
                db=db,
                account_id=account_id,
                primary_model=model,
                caller=_call,
                operation_name="approval_summary",
                # Give each attempt half the budget so a slow or hanging primary
                # still leaves room for the fallback inside the overall deadline.
                attempt_timeout=SUMMARY_ATTEMPT_TIMEOUT_SECONDS,
            ),
            timeout=SUMMARY_TIMEOUT_SECONDS,
        )
    except asyncio.TimeoutError:
        logger.warning(
            "Approval summary timed out after %ss for tool %s",
            SUMMARY_TIMEOUT_SECONDS,
            tool_name,
        )
        return None
    except Exception as exc:
        logger.warning(
            "Approval summary generation failed for tool %s: %s",
            tool_name,
            type(exc).__name__,
        )
        return None

    if not summary:
        logger.warning(
            "Approval summary model returned empty output for tool %s; "
            "caller will use the deterministic fallback",
            tool_name,
        )
        return None
    if any(ch.isnumeric() for ch in summary):
        return None
    return summary

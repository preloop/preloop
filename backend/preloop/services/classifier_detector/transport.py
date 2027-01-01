"""Send classifier calls to a local model (#2760 section 2).

The call goes through the existing provider path: the runner tunnel
(:func:`runner_completion`) for runner-registered models, the auxiliary
litellm client for private endpoints. It does not go through the gateway
endpoint, so it is never evaluated against model I/O rules (no recursion),
never captured, and never billed as agent traffic. It uses temperature 0, a
small ``max_tokens``, no tools, and a ``json_schema`` response format.

Locality is checked again when the transport is built: a model row edited
after the policy was applied to point at a hosted provider makes the
classifier unavailable, never called.
"""

from __future__ import annotations

import logging
from types import SimpleNamespace
from typing import Any, Dict, Optional

from sqlalchemy.orm import Session

from preloop.services.classifier_detector.client import (
    UNAVAILABLE_MODEL_MISSING,
    UNAVAILABLE_NOT_LOCAL,
    ClassifierCall,
    ClassifierTransport,
    ClassifierTransportError,
    ClassifierUnavailableError,
    TransportReply,
)
from preloop.services.classifier_detector.locality import (
    MODEL_NOT_FOUND,
    check_classifier_model,
)
from preloop.services.outbound import model_call

logger = logging.getLogger(__name__)

#: Model parameters forwarded to a runner model (thinking switches and
#: sampling knobs an operator sets on the model row).
_RUNNER_PASSTHROUGH_PARAMETERS = ("chat_template_kwargs", "seed", "top_k", "min_p")


def _without_thinking(kwargs: Any) -> Dict[str, Any]:
    """``chat_template_kwargs`` with thinking switched off.

    llama.cpp, vLLM and SGLang pass these to the model's chat template;
    Qwen-style templates read ``enable_thinking``, templates that do not know
    it ignore it. An operator's other keys are kept; ``enable_thinking`` is
    always false for a classifier call, because a thinking model spends the
    small reply budget on ``reasoning_content`` and returns empty content.
    """
    merged: Dict[str, Any] = dict(kwargs) if isinstance(kwargs, dict) else {}
    merged["enable_thinking"] = False
    return merged


def _message_field(message: Any, name: str) -> Any:
    value = getattr(message, name, None)
    if value is None and isinstance(message, dict):
        value = message.get(name)
    return value


def _reply_from_response(response: Any) -> TransportReply:
    """Content and usage from an OpenAI-shaped completion response.

    Only whether ``reasoning_content`` was present is kept (to explain an
    empty reply), never its text.
    """
    try:
        message = response.choices[0].message
    except (AttributeError, IndexError, KeyError, TypeError):
        message = None
    content = _message_field(message, "content") if message is not None else None
    reasoning = (
        _message_field(message, "reasoning_content") if message is not None else None
    )
    usage = getattr(response, "usage", None)
    return TransportReply(
        content=content if isinstance(content, str) else None,
        prompt_tokens=getattr(usage, "prompt_tokens", None),
        completion_tokens=getattr(usage, "completion_tokens", None),
        reasoning=isinstance(reasoning, str) and bool(reasoning.strip()),
    )


def _runner_transport(model: Any) -> ClassifierTransport:
    from preloop.services.runner_model_proxy import runner_completion

    if not getattr(model, "runner_id", None):
        raise ClassifierUnavailableError(UNAVAILABLE_MODEL_MISSING, "runner deleted")
    parameters = getattr(model, "model_parameters", None) or {}
    snapshot = SimpleNamespace(
        id=model.id,
        account_id=model.account_id,
        runner_id=model.runner_id,
        api_endpoint=model.api_endpoint,
    )
    identifier = model.model_identifier
    extra: Dict[str, Any] = {
        key: parameters[key]
        for key in _RUNNER_PASSTHROUGH_PARAMETERS
        if isinstance(parameters, dict) and key in parameters
    }

    def send(call: ClassifierCall) -> TransportReply:
        body: Dict[str, Any] = dict(extra)
        body.update(
            model=identifier,
            messages=call.messages,
            temperature=call.temperature,
            max_tokens=call.max_tokens,
            stream=False,
        )
        if call.response_format is not None:
            body["response_format"] = call.response_format
        if call.cache_prompt:
            # llama.cpp keeps the KV cache of the identical system prefix.
            body["cache_prompt"] = True
        if call.disable_thinking:
            body["chat_template_kwargs"] = _without_thinking(
                body.get("chat_template_kwargs")
            )
        try:
            response = runner_completion(
                snapshot, body, stream=False, total_seconds=max(call.timeout_s, 0.1)
            )
        except Exception as exc:  # noqa: BLE001 - every failure is unavailable
            raise ClassifierTransportError(type(exc).__name__) from exc
        return _reply_from_response(response)

    return send


#: litellm routes whose upstream is an OpenAI-compatible server (llama.cpp,
#: vLLM, LM Studio) that accepts ``cache_prompt`` and ``chat_template_kwargs``
#: in the body.
_EXTRA_BODY_PREFIXES = ("openai/", "hosted_vllm/", "lm_studio/", "llamafile/")


def _accepts_extra_body(litellm_model: str) -> bool:
    return str(litellm_model).startswith(_EXTRA_BODY_PREFIXES)


def _endpoint_transport(db: Session, model: Any) -> ClassifierTransport:
    import litellm

    from preloop.services.litellm_routing import to_litellm_model
    from preloop.services.model_credentials import (
        build_aux_kwargs,
        resolve_model_call_credentials,
    )

    try:
        creds = resolve_model_call_credentials(model, db=db)
    except Exception as exc:  # noqa: BLE001 - every failure is unavailable
        raise ClassifierTransportError(type(exc).__name__) from exc
    litellm_model = to_litellm_model(model)
    # Credentials and model parameters are resolved now, while the session
    # is open; the call itself does not touch the database.
    base = build_aux_kwargs(
        model,
        creds,
        call_site_kwargs={"model": litellm_model, "messages": []},
    )

    def send(call: ClassifierCall) -> TransportReply:
        kwargs = dict(base)
        kwargs.update(
            model=litellm_model,
            messages=call.messages,
            temperature=call.temperature,
            max_tokens=call.max_tokens,
            timeout=max(call.timeout_s, 0.1),
            stream=False,
        )
        if call.response_format is not None:
            kwargs["response_format"] = call.response_format
        kwargs.pop("tools", None)
        if _accepts_extra_body(litellm_model) and (
            call.cache_prompt or call.disable_thinking
        ):
            extra_body = dict(kwargs.get("extra_body") or {})
            if call.cache_prompt:
                extra_body["cache_prompt"] = True
            if call.disable_thinking:
                # Operator kwargs may sit at the top level or in extra_body.
                operator: Dict[str, Any] = {}
                for source in (
                    kwargs.pop("chat_template_kwargs", None),
                    extra_body.get("chat_template_kwargs"),
                ):
                    if isinstance(source, dict):
                        operator.update(source)
                extra_body["chat_template_kwargs"] = _without_thinking(operator)
            kwargs["extra_body"] = extra_body
        try:
            response = model_call(litellm.completion, **kwargs)
        except Exception as exc:  # noqa: BLE001 - every failure is unavailable
            raise ClassifierTransportError(type(exc).__name__) from exc
        return _reply_from_response(response)

    return send


def build_local_transport(
    db: Session, account_id: Any, alias: str
) -> ClassifierTransport:
    """Resolve ``alias``, re-check locality, and return a transport.

    Args:
        db: Database session; used only while building the transport.
        account_id: Account that owns the classifier.
        alias: The classifier's ``model``.

    Returns:
        A transport for the resolved local model.

    Raises:
        ClassifierUnavailableError: The alias no longer resolves, or resolves to
            a model that is not local.
    """
    check = check_classifier_model(db, account_id, alias)
    if not check.ok or check.model is None:
        reason = (
            UNAVAILABLE_MODEL_MISSING
            if check.problem == MODEL_NOT_FOUND
            else UNAVAILABLE_NOT_LOCAL
        )
        logger.warning("Classifier model unusable alias=%s reason=%s", alias, reason)
        raise ClassifierUnavailableError(reason)
    return transport_for_model(db, check.model)


def transport_for_model(db: Session, model: Any) -> ClassifierTransport:
    """A transport for an already resolved local ``model``.

    The caller must have checked locality (:func:`check_classifier_model`).

    Args:
        db: Database session; used only while building the transport.
        model: The resolved, local model row.

    Returns:
        A transport for the model.
    """
    if getattr(model, "endpoint_type", None) == "runner":
        return _runner_transport(model)
    return _endpoint_transport(db, model)


def transport_error_reason(exc: Optional[BaseException]) -> str:
    """Short, text-free reason for a transport failure (for reports)."""
    return type(exc).__name__ if exc is not None else "unknown"

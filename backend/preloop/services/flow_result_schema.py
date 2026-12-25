"""Per-flow result schema: checked at flow save, applied at result capture (#868).

A flow may carry an optional JSON Schema (draft 2020-12) for the
``result.json`` document its agent writes. When the flow sets one and keeps
``validate_result`` on, the orchestrator validates the captured, sanitized
document against it. A document that does not conform turns a run that would
have SUCCEEDED into FAILED with ``failure_category: result_schema_invalid``;
the document itself is still persisted so a consumer can inspect it.

The CRA presets are exempt: they have a dedicated validator
(:mod:`preloop.cra.validate`) and the generic one is not applied on top.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from heapq import nsmallest
from typing import Any, Mapping, Optional
from urllib.parse import urlsplit

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError, ValidationError

#: Largest accepted schema, as compact JSON text.
RESULT_SCHEMA_MAX_BYTES = 64 * 1024
#: Most validation errors stored and returned for one document.
RESULT_SCHEMA_MAX_ERRORS = 20
#: Longest stored error message.
RESULT_SCHEMA_MAX_MESSAGE = 300

#: Error message prefix; ``derive_failure_category`` matches on it.
RESULT_SCHEMA_INVALID_MESSAGE = "Result document does not match the flow result schema"

#: What ``validate_result_document`` records when there is no document.
NO_RESULT_CAPTURED = "No result.json was captured"
#: The same for native-result runs, which are asked for a final answer and
#: never for a result.json file. Each names what was actually observed.
NO_NATIVE_ANSWER = "No final answer was captured"
NATIVE_ANSWER_NOT_JSON = "The final answer was not valid JSON"
NATIVE_ANSWER_NOT_OBJECT = "The final answer was not a JSON object"
#: The answer arrived in the native result transport, but the process that
#: finished the run could not select from it. A control-plane failure.
NATIVE_SELECTION_UNAVAILABLE = (
    "Result selection failed: the agent's answer arrived in the native result "
    "transport, but this run had no native result decision to select it with"
)
#: A native-result run whose model request failed before any answer existed.
MODEL_REQUEST_FAILED = (
    "No final answer was written because the model request failed; see the "
    "provider error in the execution's error message"
)
#: Most other failing paths named after the first error in the message.
RESULT_SCHEMA_MESSAGE_PATHS = 8


class ResultSchemaError(ValueError):
    """A flow's result schema is invalid for its configured result mode."""

    category = "model_config"


#: Keys the runner and control plane add to a result next to the agent's
#: document (host-exec harness envelope, gateway metering, container
#: termination). They are not validated against the flow's schema.
PLATFORM_RESULT_KEYS = frozenset(
    {
        "container_termination",
        "harness",
        "session_id",
        "usage",
        "premium_requests",
        "model",
        "num_turns",
        "requested_model",
        "publication_recovery",
        "gateway_metered",
        "gateway_call_check",
        "cli_model_calls",
        "cli_model_calls_kind",
        "gateway_request_count",
        "gateway_bypass_allowed",
        "host_read_only_review",
        "host_publication",
    }
)


def has_agent_document(result: Any) -> bool:
    """Whether a stored result holds something the agent reported.

    A run that ended without a report can still carry platform facts (harness,
    usage, publication state) and the runner's own bare ``status``. Those are
    not a result anybody can act on.

    Args:
        result: The stored or incoming result value.

    Returns:
        True when at least one member is the agent's own.
    """
    if not isinstance(result, Mapping):
        return False
    return any(
        key not in PLATFORM_RESULT_KEYS and key != "status" and not key.startswith("_")
        for key in map(str, result)
    )


def check_result_schema(schema: Any) -> Optional[dict[str, Any]]:
    """Validate a flow's ``result_schema`` at save time.

    Args:
        schema: The submitted schema, or None to clear it.

    Returns:
        The schema unchanged, or None.

    Raises:
        ResultSchemaError: When the schema is not an object, exceeds
            :data:`RESULT_SCHEMA_MAX_BYTES`, or is not a valid draft
            2020-12 JSON Schema.
    """
    if schema is None:
        return None
    if not isinstance(schema, dict):
        raise ResultSchemaError("result_schema must be a JSON object")
    try:
        size = len(json.dumps(schema, separators=(",", ":")).encode("utf-8"))
    except (TypeError, ValueError) as exc:
        raise ResultSchemaError(f"result_schema is not valid JSON: {exc}") from exc
    if size > RESULT_SCHEMA_MAX_BYTES:
        raise ResultSchemaError(
            f"result_schema is {size} bytes; the limit is "
            f"{RESULT_SCHEMA_MAX_BYTES} bytes"
        )
    try:
        Draft202012Validator.check_schema(schema)
    except SchemaError as exc:
        where = _json_path(exc.path)
        raise ResultSchemaError(
            f"result_schema is not a valid JSON Schema (draft 2020-12) at "
            f"{where}: {_bounded(exc.message)}"
        ) from exc
    return schema


#: Providers whose every model answers through OpenAI strict structured
#: output (``text.format`` / ``response_format`` with ``strict: true``).
STRICT_OUTPUT_PROVIDERS = frozenset({"openai-codex"})

#: Keywords OpenAI strict structured output rejects, and what to use instead.
#: Source: OpenAI Structured Outputs, "Supported schemas"
#: (https://developers.openai.com/api/docs/guides/structured-outputs#supported-schemas):
#: composition keywords ``allOf``, ``not``, ``dependentRequired``,
#: ``dependentSchemas``, ``if``, ``then``, ``else`` are not supported; only
#: ``anyOf`` is, and not at the root; every object needs
#: ``additionalProperties: false`` and every property in ``required``. The
#: provider also answers ``'oneOf' is not permitted`` for ``oneOf``. The
#: remaining entries are keywords outside the documented subset.
STRICT_OUTPUT_UNSUPPORTED: dict[str, str] = {
    "oneOf": "use anyOf with the same branches",
    "allOf": "merge the subschemas into one schema",
    "not": "list the allowed values with enum or anyOf",
    "if": "use anyOf with one branch per case",
    "then": "use anyOf with one branch per case",
    "else": "use anyOf with one branch per case",
    "dependentRequired": (
        "list every property in required and give optional ones a nullable type"
    ),
    "dependentSchemas": (
        "list every property in required and give optional ones a nullable type"
    ),
    "patternProperties": "name each property under properties",
    "propertyNames": "name each property under properties",
    "unevaluatedProperties": "set additionalProperties to false",
    "prefixItems": "use items with one schema for every element",
    "contains": "use items with one schema for every element",
    "unevaluatedItems": "use items with one schema for every element",
}


def uses_openai_strict_results(model: Any) -> bool:
    """Identify OpenAI strict-output families without restricting other providers.

    JSON-mode fallbacks (including DeepSeek) and other model families retain
    their existing schemas and capture-time validation.
    """
    from preloop.services.litellm_routing import OPENAI_COMPATIBLE_PROVIDERS

    provider = str(getattr(model, "provider_name", "") or "").strip().lower()
    identifier = str(getattr(model, "model_identifier", "") or "").strip().lower()
    endpoint = str(getattr(model, "api_endpoint", "") or "")
    try:
        host = (urlsplit(endpoint).hostname or "").lower()
    except ValueError:
        return False
    if provider in OPENAI_COMPATIBLE_PROVIDERS:
        return False
    if provider in STRICT_OUTPUT_PROVIDERS:
        # The Codex backend of a ChatGPT plan: the gateway always forwards
        # these models to OpenAI's Codex Responses endpoint, whose
        # structured output is strict whatever the model is called.
        return True
    identifier = identifier.removeprefix("openai/")
    if identifier.startswith("gpt-oss"):
        return False
    openai_family = identifier.startswith(("gpt-", "o1", "o3", "o4", "chatgpt-"))
    if provider in {"azure", "azure_openai"}:
        azure_host = host.endswith(
            (
                ".openai.azure.com",
                ".cognitiveservices.azure.com",
                ".services.ai.azure.com",
            )
        )
        return openai_family and (not host or azure_host)
    if provider == "openrouter" or host == "openrouter.ai":
        return openai_family and (not host or host == "openrouter.ai")
    return provider == "openai" and (not host or host == "api.openai.com")


def check_native_result_schema(schema: Any) -> None:
    """Check the strict JSON Schema contract sent by Codex to Responses.

    Capture-only schemas remain unrestricted draft 2020-12. Do not add closed
    objects or required fields automatically: that would narrow the authored
    schema's validation semantics. Walk schema locations, never example/default
    data, and leave references intact (their definitions are checked separately).

    Args:
        schema: The enabled native-result schema.

    Raises:
        ResultSchemaError: When strict structured output cannot use the schema.
    """
    check_result_schema(schema)

    def local_reference(reference: Any, path: str) -> Any:
        if not isinstance(reference, str) or not reference.startswith("#"):
            raise ResultSchemaError(
                f"result_schema at {path}: native results require local references"
            )
        target = schema
        try:
            for part in reference[2:].split("/") if reference.startswith("#/") else []:
                part = part.replace("~1", "/").replace("~0", "~")
                if isinstance(target, list):
                    if (
                        not part.isascii()
                        or not part.isdecimal()
                        or (len(part) > 1 and part.startswith("0"))
                    ):
                        raise KeyError(part)
                    target = target[int(part)]
                else:
                    target = target[part]
            if reference != "#" and not reference.startswith("#/"):
                raise KeyError(reference)
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            raise ResultSchemaError(
                f"result_schema at {path}: unresolved reference"
            ) from exc
        return target

    root = schema
    seen: set[str] = set()
    while isinstance(root, dict) and "$ref" in root:
        reference = root["$ref"]
        if reference in seen:
            raise ResultSchemaError(
                "result_schema at $: root reference must resolve to an object"
            )
        seen.add(reference)
        root = local_reference(reference, "$")
    if not isinstance(root, dict) or root.get("type") != "object":
        raise ResultSchemaError(
            "result_schema at $: native results require an object root"
        )
    if "anyOf" in root or "anyOf" in schema:
        raise ResultSchemaError(
            "result_schema at $: native results cannot use root anyOf; "
            "make the root an object and put the alternatives in a property"
        )

    visited_references: set[str] = set()

    def visit(node: Any, path: str) -> None:
        if not isinstance(node, dict):
            raise ResultSchemaError(
                f"result_schema at {path}: native results require a schema object"
            )
        if "$ref" in node:
            reference = node["$ref"]
            target = local_reference(reference, path)
            if reference not in visited_references:
                visited_references.add(reference)
                visit(target, f"{path}.$ref({reference})")
        if (
            node.get("type") == "object"
            or "properties" in node
            or (isinstance(node.get("type"), list) and "object" in node["type"])
        ):
            if node.get("additionalProperties") is not False:
                raise ResultSchemaError(
                    f"result_schema at {path}: additionalProperties must be false "
                    "for native results; add additionalProperties: false"
                )
            properties = node.get("properties", {})
            if set(node.get("required", [])) != set(properties):
                raise ResultSchemaError(
                    f"result_schema at {path}: required must include every property "
                    "for native results (use a nullable type for optional values)"
                )
        for keyword, instead in STRICT_OUTPUT_UNSUPPORTED.items():
            if keyword in node:
                raise ResultSchemaError(
                    f"result_schema at {path}: {keyword} is unsupported "
                    f"in native results; {instead}"
                )
        for keyword in ("properties", "$defs", "definitions"):
            for name, child in node.get(keyword, {}).items():
                visit(child, f"{path}.{keyword}.{name}")
        if "items" in node:
            visit(node["items"], f"{path}.items")
        for index, child in enumerate(node.get("anyOf", [])):
            visit(child, f"{path}.anyOf[{index}]")

    visit(schema, "$")


def _json_path(parts: Any) -> str:
    path = "$"
    for part in parts:
        if isinstance(part, int):
            path += f"[{part}]"
        else:
            path += f".{part}"
    return path


def _bounded(message: str) -> str:
    if len(message) <= RESULT_SCHEMA_MAX_MESSAGE:
        return message
    return message[: RESULT_SCHEMA_MAX_MESSAGE - 3] + "..."


def _error_path(error: Any) -> str:
    parts = list(error.absolute_path)
    # A missing required property is reported on its parent object; name the
    # property itself so the path says which field the document lacks.
    if error.validator == "required" and isinstance(error.instance, Mapping):
        required = error.validator_value or []
        missing = [name for name in required if name not in error.instance]
        for name in missing:
            if f"'{name}'" in error.message:
                parts.append(name)
                break
    return _json_path(parts)


def authored_result_document(
    document: Mapping[str, Any], schema: Optional[Mapping[str, Any]]
) -> dict[str, Any]:
    """The result document as its author wrote it and as the schema sees it.

    Platform-owned runtime metadata is not part of the authored document. A
    schema that declares one of these keys still sees it.

    Args:
        document: The captured result document.
        schema: The flow's result schema, or None when it has none.

    Returns:
        A shallow copy without the undeclared :data:`PLATFORM_RESULT_KEYS`.
    """
    instance = dict(document)
    declared = schema.get("properties") if isinstance(schema, Mapping) else None
    declared = declared if isinstance(declared, Mapping) else {}
    for key in PLATFORM_RESULT_KEYS:
        if key not in declared:
            instance.pop(key, None)
    return instance


def validate_result_document(
    document: Any,
    schema: Mapping[str, Any],
    *,
    missing_message: str = NO_RESULT_CAPTURED,
) -> dict[str, Any]:
    """Validate one captured result document against a flow's schema.

    Args:
        document: The sanitized ``result.json``, or None when none was
            captured.
        schema: The flow's result schema.
        missing_message: The error recorded when ``document`` is None, for
            callers that know why there is none.

    Returns:
        ``{"valid": bool, "errors": [{"path", "message"}], "error_count": int}``
        with at most :data:`RESULT_SCHEMA_MAX_ERRORS` errors. Never raises: a
        schema that cannot be applied is reported as one error at ``$``.
    """
    if document is None:
        return {
            "valid": False,
            "errors": [{"path": "$", "message": missing_message}],
            "error_count": 1,
        }
    if not isinstance(document, Mapping):
        return {
            "valid": False,
            "errors": [{"path": "$", "message": "Result document must be an object"}],
            "error_count": 1,
        }
    instance = authored_result_document(document, schema)
    try:
        validator = Draft202012Validator(dict(schema))
        error_count = 0

        def counted_errors() -> Iterator[ValidationError]:
            nonlocal error_count
            for error in validator.iter_errors(instance):
                error_count += 1
                yield error

        # Keep the same sorted first errors and exact count without retaining
        # every ValidationError for large invalid arrays.
        found = nsmallest(
            RESULT_SCHEMA_MAX_ERRORS,
            counted_errors(),
            key=lambda err: (list(map(str, err.absolute_path)), err.message),
        )
    except Exception as exc:  # A stored schema that no longer applies.
        return {
            "valid": False,
            "errors": [
                {
                    "path": "$",
                    "message": _bounded(f"Result schema could not be applied: {exc}"),
                }
            ],
            "error_count": 1,
        }
    errors = [
        {"path": _error_path(err), "message": _bounded(err.message)}
        for err in found[:RESULT_SCHEMA_MAX_ERRORS]
    ]
    return {"valid": not found, "errors": errors, "error_count": error_count}


def flow_result_schema(flow: Any) -> Optional[dict[str, Any]]:
    """The schema to apply for ``flow``, or None when validation is off."""
    if flow is None:
        return None
    schema = getattr(flow, "result_schema", None)
    if not isinstance(schema, dict) or not schema:
        return None
    if getattr(flow, "validate_result", True) is False:
        return None
    return schema


def schema_failure_message(validation: Mapping[str, Any]) -> str:
    """Execution error message for an invalid result document.

    Args:
        validation: An outcome of :func:`validate_result_document`.

    Returns:
        The first error in full, then the count and the paths of the others
        (at most :data:`RESULT_SCHEMA_MESSAGE_PATHS`, no values).
    """
    errors = validation.get("errors") or []
    first = errors[0] if errors else {"path": "$", "message": "invalid"}
    count = int(validation.get("error_count") or len(errors) or 1)
    more = ""
    if count > 1:
        others = list(
            dict.fromkeys(
                str(error.get("path"))
                for error in errors[1:]
                if error.get("path") != first.get("path")
            )
        )
        named = ", ".join(others[:RESULT_SCHEMA_MESSAGE_PATHS])
        if len(others) > RESULT_SCHEMA_MESSAGE_PATHS:
            named += ", ..."
        more = f" (+{count - 1} more" + (f": {named})" if named else ")")
    return (
        f"{RESULT_SCHEMA_INVALID_MESSAGE}: {first.get('path')}: "
        f"{first.get('message')}{more}"
    )


_PROVIDER_SCHEMA_REJECTION_RE = re.compile(
    r"invalid schema for (?:response_format|text\.format)", re.IGNORECASE
)


def explain_provider_schema_rejection(error_message: Any, schema: Any) -> Optional[str]:
    """Reword a provider's schema refusal the way a save would have.

    A flow saved before its route was checked (or whose route changed) can
    still reach the provider with a schema the provider refuses. The run
    then fails with the provider's own text; this returns the message the
    save-time check gives for the same schema, so both say the same thing.

    Args:
        error_message: The run's failure text.
        schema: The flow's result schema.

    Returns:
        The save-time message followed by the provider's text, or None when
        the failure is not a schema refusal or the schema passes the check.
    """
    if not isinstance(error_message, str) or not (
        _PROVIDER_SCHEMA_REJECTION_RE.search(error_message)
    ):
        return None
    try:
        check_native_result_schema(schema)
    except ResultSchemaError as error:
        return (
            f"The model provider refused the result schema: {error}. "
            f"Provider response: {_bounded(error_message)}"
        )
    return None

"""Reviewed management operations, independent of the deployed OpenAPI schema."""

from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from types import MappingProxyType
from typing import Any

import yaml


class OperationClass(StrEnum):
    """Minimum handling required before considering targets or caller rights."""

    READ = "R"
    WRITE = "W"
    PROTECTED = "P"
    PERSON_ONLY = "H"


class ReadKind(StrEnum):
    """How the result of a reviewed read may reach the Preloop agent."""

    PLAIN = "plain"
    CONTENT = "content"
    CLOSED = "closed"


Route = tuple[str, str]
Review = tuple[str, OperationClass]
METHODS = frozenset("get head post put patch delete options trace".split())
SCHEMA_VERSION = 1
SCHEMA_PREFIX = "#/components/schemas/"


def _row(entry: str) -> tuple[Route, Review, ReadKind | None]:
    """Parse one reviewed row: class, method, template, id and a read's kind.

    Raises:
        ValueError: The kind is unknown, repeated, or on a row that is not a
            read.
    """
    kind, method, template, operation_id, *read = entry.split()
    reviewed = OperationClass(kind)
    # A read whose kind is missing stays closed. The table's test names it,
    # so one unreviewed row cannot stop the application.
    if len(read) > (reviewed == OperationClass.READ):
        raise ValueError(f"Only a read has a kind, and only one: {entry}")
    return (
        (method, template),
        (operation_id, reviewed),
        ReadKind(read[0]) if read else None,
    )


def _inventory() -> tuple[Mapping[Route, Review], Mapping[str, ReadKind]]:
    """Load exact route reviews from package data, rejecting conflicting rows.

    Returns:
        The reviewed class of every route, and the reviewed kind of every
        read by operation id.

    Raises:
        ValueError: A row is repeated, names an unknown kind, or carries a
            kind without being a read.
    """
    path = Path(__file__).parents[1] / "catalog" / "operation_classes.yaml"
    result: dict[Route, Review] = {}
    kinds: dict[str, ReadKind] = {}
    seen: set[str] = set()
    for entry in yaml.safe_load(path.read_text(encoding="utf-8")):
        route, review, kind = _row(entry)
        if route in result or review[0] in seen:
            raise ValueError(f"Duplicate operation review: {entry}")
        result[route] = review
        if kind is not None:
            kinds[review[0]] = kind
        seen.add(review[0])
    return MappingProxyType(result), MappingProxyType(kinds)


CORE_ROUTES, READ_KINDS = _inventory()


def classify(method: str, template: str) -> OperationClass:
    """Classify a canonical template. Unknown reads also require protection."""
    review = CORE_ROUTES.get((method.upper(), template))
    return review[1] if review else OperationClass.PROTECTED


def read_kind(operation_id: str) -> ReadKind:
    """Return the reviewed kind of a read. A read without one is closed."""
    return READ_KINDS.get(operation_id, ReadKind.CLOSED)


@dataclass(frozen=True)
class Operation:
    """Keep the original schema references until a caller needs the types."""

    operation_id: str
    method: str
    template: str
    title: str
    description: str
    kind: OperationClass
    reviewed: bool
    parameters: tuple[dict[str, Any], ...]
    request_body: dict[str, Any]
    responses: dict[str, Any]
    # Only a reviewed core read carries a kind. Every other read is closed.
    read_kind: ReadKind | None = None


def _refs(value: Any) -> Iterator[str]:
    """Enumerate local schema references without expanding recursive types."""
    if isinstance(value, dict):
        for key, child in value.items():
            if key == "$ref":
                yield child
            else:
                yield from _refs(child)
    elif isinstance(value, (tuple, list)):
        for child in value:
            yield from _refs(child)


@dataclass(frozen=True)
class Manifest:
    """A deployment's OpenAPI operations paired with independent reviews."""

    version: str
    operations: Mapping[str, Operation]
    schemas: dict[str, Any]
    reviews: Mapping[Route, Review]
    excluded_ids: tuple[str, ...] = ()

    def require_coverage(self, *, exact: bool = False) -> None:
        """Fail builds for unreviewed operations and obsolete core reviews."""
        missing = [
            f"{op.method} {op.template} ({op.operation_id})"
            for op in self.operations.values()
            if not op.reviewed
        ]
        missing.extend(self.excluded_ids)
        if missing:
            raise ValueError(f"Unreviewed operations: {', '.join(missing)}")
        if exact:
            obsolete = set(self.reviews).difference(
                (op.method, op.template) for op in self.operations.values()
            )
            if obsolete:
                raise ValueError(f"Obsolete operation reviews: {sorted(obsolete)}")

    def referenced_types(self, value: Any) -> dict[str, Any]:
        """Resolve only reachable local types, including recursive references."""
        pending = list(_refs(value))
        result: dict[str, Any] = {}
        while pending:
            ref = pending.pop()
            name = ref.removeprefix(SCHEMA_PREFIX)
            if not ref.startswith(SCHEMA_PREFIX) or name not in self.schemas:
                raise ValueError(f"Unresolved management schema: {ref}")
            if name not in result:
                result[name] = self.schemas[name]
                pending.extend(_refs(result[name]))
        return result


def build_manifest(
    schema: dict[str, Any],
    *,
    plugins: Mapping[Route, Review] | None = None,
    runtime_multi_method_routes: Mapping[str, frozenset[Route]] | None = None,
) -> Manifest:
    """Index the generated core or installed application schema.

    Args:
        schema: OpenAPI document from the release or the running API.
        plugins: Independently reviewed routes of installed extensions.
        runtime_multi_method_routes: Exact method/path sets for single FastAPI
            routes sharing an ID across verbs. Only the running bridge supplies
            these, and only without plugin reviews can it exclude a whole group.

    Returns:
        A manifest with unreviewed routes protected and ineligible for dispatch.

    Raises:
        ValueError: A review overrides core, an ID is ambiguous or a type is missing.
    """
    reviews = dict(CORE_ROUTES)
    ids = {operation_id for operation_id, _ in reviews.values()}
    for key, (operation_id, kind) in (plugins or {}).items():
        if key in reviews or operation_id in ids:
            raise ValueError(f"Conflicting plugin operation: {key}")
        reviews[key] = operation_id, OperationClass(kind)
        ids.add(operation_id)

    candidates = {} if plugins else runtime_multi_method_routes or {}
    operations: dict[str, Operation] = {}
    multi_method: dict[str, list[Operation]] = {}
    for path, item in schema["paths"].items():
        for verb in METHODS.intersection(item):
            spec = item[verb]
            method = verb.upper()
            operation_id = spec.get("operationId")
            if not operation_id or operation_id in operations:
                raise ValueError(f"Missing or duplicate operation ID: {method} {path}")
            review = reviews.get((method, path))
            reviewed = review is not None and review[0] == operation_id
            kind = review[1] if review and reviewed else OperationClass.PROTECTED
            operation = Operation(
                operation_id,
                method,
                path,
                spec.get("summary", operation_id),
                spec.get("description", ""),
                kind,
                reviewed,
                (*item.get("parameters", ()), *spec.get("parameters", ())),
                spec.get("requestBody", {}),
                spec.get("responses", {}),
                read_kind(operation_id)
                if reviewed and kind == OperationClass.READ
                else ReadKind.CLOSED
                if kind == OperationClass.READ
                else None,
            )
            if operation_id in candidates:
                multi_method.setdefault(operation_id, []).append(operation)
            else:
                operations[operation_id] = operation

    # Check every verb against the review table, even when its ID has drifted.
    excluded: list[str] = []
    for operation_id, group in multi_method.items():
        if len(group) == 1:
            operations[operation_id] = group[0]
            continue
        routes = {(op.method, op.template) for op in group}
        if (
            operation_id in ids
            or not routes.isdisjoint(reviews)
            or len({op.template for op in group}) != 1
            or routes != candidates[operation_id]
        ):
            raise ValueError(f"Missing or duplicate operation ID: {operation_id}")
        excluded.append(operation_id)

    version = schema.get("info", {}).get("version", "")
    manifest = Manifest(
        f"{SCHEMA_VERSION}:{version}",
        MappingProxyType(operations),
        schema.get("components", {}).get("schemas", {}),
        MappingProxyType(reviews),
        tuple(excluded),
    )
    # Validate edges once, without inlining types into each operation.
    for ref in _refs((schema["paths"], manifest.schemas)):
        if (
            not ref.startswith(SCHEMA_PREFIX)
            or ref.removeprefix(SCHEMA_PREFIX) not in manifest.schemas
        ):
            raise ValueError(f"Unresolved management schema: {ref}")
    return manifest


def _closed(value: Any) -> Any:
    """Close structured input objects even when a model ignores extra fields."""
    if isinstance(value, list):
        return [_closed(child) for child in value]
    if not isinstance(value, dict):
        return value
    result = {key: _closed(child) for key, child in value.items()}
    if value.get("type") == "object" or "properties" in value:
        result.setdefault("additionalProperties", False)
    return result


def argument_schema(manifest: Manifest, op: Operation) -> dict[str, Any]:
    """Build the exact JSON-only path, query and body contract on demand."""
    fields: dict[str, Any] = {}
    required = []
    for location in ("path", "query"):
        params = [p for p in op.parameters if p["in"] == location]
        needed = [p["name"] for p in params if p.get("required")]
        if needed:
            required.append(location)
        fields[location] = {
            "type": "object",
            "properties": {p["name"]: p["schema"] for p in params},
            "required": needed,
        }
    if op.request_body:
        content = op.request_body.get("content", {}).get("application/json")
        if not content or "schema" not in content:
            raise ValueError("This operation requires a secure form.")
        fields["body"] = content["schema"]
        if op.request_body.get("required"):
            required.append("body")
    schema: dict[str, Any] = _closed(
        {
            "type": "object",
            "properties": fields,
            "required": required,
            "components": {"schemas": manifest.referenced_types(fields)},
        }
    )
    return schema

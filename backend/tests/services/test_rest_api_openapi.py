"""Reading OpenAPI documents, which are untrusted input."""

import json
import time
from typing import Any

import pytest

from preloop.services.rest_api import openapi
from preloop.services.rest_api.errors import RestApiError
from preloop.services.rest_api.request import input_schema
from tests.rest_api_upstream import SPEC


def document(paths: dict[str, Any], **extra: Any) -> str:
    """A minimal document with these paths."""
    return json.dumps({"openapi": "3.0.0", "info": {}, "paths": paths, **extra})


def only(paths: dict[str, Any], **extra: Any) -> openapi.ParsedOperation:
    """The single operation of a document."""
    (operation,) = openapi.parse_document(document(paths, **extra)).operations
    return operation


def test_reads_operations_servers_and_credentials() -> None:
    """Names, arguments and bodies come out as an agent will see them."""
    parsed = openapi.parse_document(
        json.dumps(SPEC), source_url="https://api.example.com/docs/openapi.json"
    )

    assert (parsed.title, parsed.version) == ("Example CRM", "2026-01-01")
    assert parsed.base_urls == ["https://api.example.com"]
    assert parsed.auth.auth_type == "bearer"
    by_key = {item.operation.key: item for item in parsed.operations}
    assert set(by_key) == {
        "GET /v1/profiles",
        "POST /v1/profiles",
        "GET /v1/profiles/{id}",
        "DELETE /v1/profiles/{id}",
    }
    assert all(item.unsupported is None for item in by_key.values())
    listing = by_key["GET /v1/profiles"].operation
    assert listing.name == "list_profiles"
    # An argument must be an identifier, or the gateway cannot accept it.
    assert list(input_schema(listing)["properties"]) == ["page_size"]
    created = input_schema(by_key["POST /v1/profiles"].operation)
    assert created["required"] == ["body"]
    body = created["properties"]["body"]
    # Read-only fields are not sent, and the recursive reference ends.
    assert set(body["properties"]) == {"name", "manager"}
    assert body["required"] == ["name"]
    assert body["properties"]["manager"] == {}


@pytest.mark.parametrize(
    ("scheme", "expected"),
    [
        ({"type": "http", "scheme": "basic"}, ("basic", None, None)),
        ({"type": "oauth2", "flows": {}}, ("bearer", None, None)),
        (
            {"type": "apiKey", "in": "header", "name": "X-Token"},
            ("api_key", "X-Token", "header"),
        ),
        (
            {"type": "apiKey", "in": "query", "name": "key"},
            ("api_key", "key", "query"),
        ),
        (
            {"type": "apiKey", "in": "header", "name": "Authorization"},
            ("bearer", None, None),
        ),
        ({"type": "apiKey", "in": "cookie", "name": "sid"}, ("none", None, None)),
    ],
)
def test_suggests_the_documented_authentication(
    scheme: dict[str, Any], expected: tuple[str, str | None, str | None]
) -> None:
    """The form starts with what the document says."""
    parsed = openapi.parse_document(
        document({"/a": {"get": {}}}, components={"securitySchemes": {"s": scheme}})
    )
    auth = parsed.auth
    assert (auth.auth_type, auth.key_name, auth.key_in) == expected


def test_credential_parameters_are_not_tool_arguments() -> None:
    """An agent is never asked for the key that Preloop adds itself."""
    parameters = [
        {"name": "key", "in": "query", "required": True},
        {"name": "Authorization", "in": "header", "required": True},
        {"name": "Host", "in": "header"},
        {"name": "q", "in": "query"},
    ]
    schemes = {
        "securitySchemes": {"s": {"type": "apiKey", "in": "query", "name": "key"}}
    }
    found = only({"/a": {"get": {"parameters": parameters}}}, components=schemes)

    assert found.unsupported is None
    assert [item.name for item in found.operation.parameters] == ["q"]


@pytest.mark.parametrize(
    ("operation", "reason"),
    [
        (
            {"requestBody": {"content": {"multipart/form-data": {}}}},
            "Sends multipart/form-data",
        ),
        ({"servers": [{"url": "https://other.example.com"}]}, "own server address"),
        (
            {"parameters": [{"name": "sid", "in": "cookie", "required": True}]},
            "Requires the cookie parameter sid",
        ),
        ({"parameters": [{"$ref": "other.yaml#/a"}]}, "another document"),
        ({"requestBody": {"$ref": "https://example.com/b"}}, "another document"),
    ],
)
def test_explains_what_cannot_be_called(operation: dict[str, Any], reason: str) -> None:
    """Such an operation is listed with the reason, not dropped or guessed."""
    assert reason in (only({"/a": {"post": operation}}).unsupported or "")


def test_names_are_unique_and_valid() -> None:
    """Colliding or odd operation ids still give distinct tool names."""
    parsed = openapi.parse_document(
        document(
            {
                "/a": {"get": {"operationId": "Get Things!"}},
                "/b": {"get": {"operationId": "get_things"}},
                "/3d/{x}": {"get": {}},
                "/c": {"get": {"operationId": "x" * 200}},
                "/d": {"get": {"operationId": "x" * 201}},
            }
        )
    )
    names = [item.operation.name for item in parsed.operations]
    assert names[:3] == ["get_things", "get_things_2", "get_3d_x"]
    assert len(set(names)) == 5
    assert max(len(name) for name in names) == 64


@pytest.mark.parametrize(
    ("content", "message"),
    [
        ("{", "not valid JSON or YAML"),
        ("a: [", "not valid JSON or YAML"),
        ("- 1", "not an OpenAPI 3 document"),
        ('{"swagger": "2.0", "paths": {}}', "Swagger 2.0"),
        ('{"openapi": "3.0.0"}', "no operations"),
        ("!!python/object/apply:os.system ['true']", "not valid JSON or YAML"),
        ("x" * (openapi.MAX_DOCUMENT_BYTES + 1), "larger than 5 MB"),
    ],
)
def test_refuses_unusable_documents(content: str, message: str) -> None:
    """The message says what to do, without echoing the document."""
    with pytest.raises(RestApiError, match=message):
        openapi.parse_document(content)


def test_a_small_document_cannot_expand_without_bound() -> None:
    """Nested YAML aliases and wide references stop at the node budget."""

    def content(count: int) -> str:
        levels = "x0: &x0 [1, 2, 3, 4, 5, 6, 7, 8, 9]\n" + "".join(
            f"x{i}: &x{i} [{', '.join([f'*x{i - 1}'] * 9)}]\n"
            for i in range(1, count + 1)
        )
        schema = f"{{type: string, default: *x{count}}}"
        return levels + (
            "openapi: 3.0.0\npaths:\n  /a:\n    get:\n      parameters:\n"
            f"        - {{name: q, in: query, schema: {schema}}}\n"
        )

    started = time.monotonic()
    (found,) = openapi.parse_document(content(5)).operations
    assert found.operation.parameters[0].value_schema == {"type": "string"}

    with pytest.raises(RestApiError, match="repeats too much"):
        openapi.parse_document(content(9))

    schemas: dict[str, Any] = {"S0": {"type": "object"}}
    for i in range(1, 20):
        ref = {"$ref": f"#/components/schemas/S{i - 1}"}
        schemas[f"S{i}"] = {"type": "object", "properties": {"a": ref, "b": ref}}
    body = {
        "content": {
            "application/json": {"schema": {"$ref": "#/components/schemas/S19"}}
        }
    }
    wide = only(
        {"/a": {"post": {"requestBody": body}}}, components={"schemas": schemas}
    )
    assert len(json.dumps(wide.operation.stored())) < 1000
    assert time.monotonic() - started < 5


def test_yaml_dates_and_30_keywords_become_json_schema() -> None:
    """Stored definitions are JSON, whatever YAML made of the values."""
    content = """
openapi: 3.0.0
info: {version: 2026-04-01}
paths:
  /a:
    get:
      parameters:
        - name: since
          in: query
          schema:
            type: number
            nullable: true
            default: 2026-04-01
            minimum: 1
            exclusiveMinimum: true
            example: 2
"""
    parsed = openapi.parse_document(content)
    assert parsed.version == "2026-04-01"
    assert parsed.operations[0].operation.stored()["parameters"][0]["schema"] == {
        "type": ["number", "null"],
        "default": "2026-04-01",
        "exclusiveMinimum": 1,
    }


@pytest.mark.parametrize(
    "name", ["X-HTTP-Method-Override", "X-HTTP-Method", "X-Method-Override"]
)
def test_a_header_cannot_replace_the_method(name: str) -> None:
    """A read stays a read, whatever the document or a person declares."""
    from preloop.models.schemas.rest_api import RestOperation

    read = {"parameters": [{"name": name, "in": "header"}]}
    assert name not in repr(only({"/a": {"get": read}}))
    with pytest.raises(ValueError, match="header"):
        RestOperation.model_validate(
            {"method": "GET", "path": "/a", "name": "a", **read}
        )

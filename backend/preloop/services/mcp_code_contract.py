"""Input contract for the version-one MCP Code Mode endpoint."""

from typing import Any, Literal, cast
from uuid import UUID

from esprima.error_handler import Error  # type: ignore[import-untyped]
from pydantic import BaseModel, Field, field_validator, model_validator

from preloop.services.code_call_inspection import BoundedParser, Budget

EXAMPLE = 'async (tools) => { return await tools.call("ID", {"issue":1}) }'
_PREFIX = "async (tools, inputs) => {\n"
_INITIALIZER = "const value =\n"
_PARSE_ERRORS = (
    Error,
    RecursionError,
    ValueError,
    IndexError,
    TypeError,
    OverflowError,
)


def _statements(source: str, budget: Budget) -> list[Any]:
    """Parse inside an async function to allow top-level await and return."""
    parser = BoundedParser(_PREFIX + source + "\n}", budget)
    parser.config.range = True
    program = parser.parseScript()
    if len(program.body) != 1:
        raise ValueError("Expected one function")
    arrow = program.body[0].expression
    if arrow.type != "ArrowFunctionExpression" or arrow.body.type != "BlockStatement":
        raise ValueError("Expected one function body")
    return cast(list[Any], arrow.body.body)


def normalize_source(source: str) -> str:
    """Adapt JavaScript once, before hashing, pin checks and worker admission.

    Parse an initializer first so anonymous functions and object literals are
    unambiguous. Keep unsupported syntax on the original function-only path.
    Never retry a failed execution, which could repeat a child call.
    """
    budget = Budget()
    try:
        statements = _statements(_INITIALIZER + source, budget)
    except _PARSE_ERRORS:
        statements = []
    if len(statements) == 1 and len(statements[0].declarations) == 1:
        declaration = statements[0]
        node = declaration.declarations[0].init
        # Drop only a parsed terminator, preserving trailing comments and
        # the exact bytes of function values accepted by existing flows.
        end = declaration.range[1] - len(_PREFIX) - len(_INITIALIZER)
        if source[end - 1] == ";":
            source = source[: end - 1] + source[end:]
        if node.type in {"ArrowFunctionExpression", "FunctionExpression"}:
            if node.isAsync:
                return source
            source = f"(\n{source}\n)(tools, inputs)"
        return _PREFIX + "return (\n" + source + "\n)\n}"

    try:
        body = _statements(source, budget)
    except _PARSE_ERRORS:
        return source
    if body and body[-1].type == "ExpressionStatement":
        start = body[-1].range[0] - len(_PREFIX)
        source = source[:start] + "return " + source[start:]
    return _PREFIX + source + "\n}"


class CodeExecute(BaseModel, strict=True, extra="forbid"):
    """Run JavaScript in read mode by default. Search first.

    Supply source as a function, invoked function, expression or statements
    with a return value. Writes need a fresh UUIDv4 request_id and human
    review. Use await tools.propose(id, args) in plan mode for writes without
    results. Interactive calls wait for decisions. Reviewed modes allow 32
    calls in 100 seconds.
    """

    source: str = Field(min_length=1, max_length=16384)
    mode: Literal["read", "interactive", "plan"] = "read"
    request_id: str | None = Field(default=None, pattern=r"^[a-zA-Z0-9._:-]{1,128}$")

    @model_validator(mode="after")
    def require_write_id(self) -> "CodeExecute":
        """Only explicit write modes can use the live approval protocol."""
        if self.mode != "read" and (
            not self.request_id
            or UUID(self.request_id).version != 4
            or str(UUID(self.request_id)) != self.request_id
        ):
            raise ValueError("A canonical UUIDv4 request ID is required.")
        return self

    @staticmethod
    def validate_source(value: str) -> str:
        """Bound the UTF-8 bytes of a submitted or saved script."""
        if not value.strip() or len(value.encode()) > 16384:
            raise ValueError("Provide 1 to 16384 bytes of JavaScript.")
        return value

    @field_validator("source")
    @classmethod
    def prepare_source(cls, value: str) -> str:
        """Check size before parsing and again after wrapping."""
        cls.validate_source(value)
        return cls.validate_source(normalize_source(value))

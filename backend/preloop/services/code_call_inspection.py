"""Bounded static inspection of JavaScript submitted to an MCP execute tool."""

from __future__ import annotations

from collections import ChainMap
from dataclasses import dataclass
from time import thread_time
from typing import Any
from urllib.parse import urlsplit

from esprima.error_handler import Error
from esprima.parser import Parser
from esprima.scanner import RawToken, Scanner
from esprima.token import Token

MAX_SOURCE = 256 * 1024
MAX_STEPS = 4096
MAX_PATH = 1024
MAX_REQUESTS = 64
MAX_SECONDS = 0.25
UNKNOWN = "{…}"
# A field or element of a JSON response has unknown content, but no client.
DATA = object()
# Computed primitives cannot supply a trusted property name. A projection may
# also hide a local alias, so it cannot be part of a request options tree.
SCALAR = object()
ARRAY_LENGTH = object()
PROJECTION = object()
FETCH_RESPONSE = object()
CAUGHT = object()
UNSAFE_KEYS = frozenset(
    {"__proto__", "prototype", "constructor", "then", "toString", "valueOf", "toJSON"}
)
UNINITIALIZED = object()
# These may participate in a path, but do not confer data or alias privileges.
EXTERNAL = object()
UNDEFINED = object()
MUTABLE = object()
BLOB = object()
CALLBACK_METHODS = {
    "map",
    "flatMap",
    "filter",
    "reduce",
    "reduceRight",
    "forEach",
    "find",
    "findIndex",
    "findLast",
    "findLastIndex",
    "some",
    "every",
    "sort",
}
PURE_GLOBALS = {
    "Boolean",
    "Number",
    "String",
    "parseInt",
    "parseFloat",
    "isNaN",
    "isFinite",
}
PURE_STATICS = {
    "Array": {"isArray"},
    "JSON": {"parse", "stringify"},
    "Object": {"keys", "values", "entries"},
    "Number": {
        "isFinite",
        "isInteger",
        "isNaN",
        "isSafeInteger",
        "parseInt",
        "parseFloat",
    },
    "Math": {
        "abs",
        "acos",
        "acosh",
        "asin",
        "asinh",
        "atan",
        "atan2",
        "atanh",
        "cbrt",
        "ceil",
        "clz32",
        "cos",
        "cosh",
        "exp",
        "expm1",
        "floor",
        "fround",
        "hypot",
        "imul",
        "log",
        "log10",
        "log1p",
        "log2",
        "max",
        "min",
        "pow",
        "round",
        "sign",
        "sin",
        "sinh",
        "sqrt",
        "tan",
        "tanh",
        "trunc",
    },
}
RESERVED_BUILTINS = PURE_GLOBALS | PURE_STATICS.keys() | {"Promise", "FormData", "Blob"}
DATA_METHODS = {
    "at",
    "charAt",
    "charCodeAt",
    "codePointAt",
    "concat",
    "endsWith",
    "flat",
    "includes",
    "indexOf",
    "join",
    "lastIndexOf",
    "localeCompare",
    "padEnd",
    "padStart",
    "repeat",
    "replace",
    "replaceAll",
    "reverse",
    "slice",
    "split",
    "startsWith",
    "substring",
    "substr",
    "toLowerCase",
    "toUpperCase",
    "trim",
    "trimEnd",
    "trimStart",
    "toReversed",
}
READ_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
METHOD_OVERRIDE_HEADERS = frozenset(
    {"x-http-method-override", "x-http-method", "x-method-override"}
)
VERB_MEMBERS = frozenset(
    {"get", "head", "options", "post", "put", "delete", "patch", "trace", "connect"}
)


@dataclass(frozen=True)
class Profile:
    """Static call patterns available in one execution environment."""

    client: str = ""
    request: bool = False
    verbs: bool = False
    fetch: bool = True
    language: str = "javascript"
    argument: str = "code"
    path_keys: tuple[str, ...] = ("path", "url")
    request_default: str = ""


class UnreadableError(ValueError):
    """The program exceeded the supported language or work budget."""


class Budget:
    """A per-inspection token and AST-work budget with a CPU deadline."""

    def __init__(self) -> None:
        self.left = MAX_STEPS
        self.deadline = thread_time() + MAX_SECONDS

    def step(self) -> None:
        self.left -= 1
        self.check()

    def check(self) -> None:
        """Check time independently of token and node counts."""
        if self.left < 0 or thread_time() >= self.deadline:
            raise UnreadableError("Inspection limit reached")


class BoundedScanner(Scanner):
    """Check time inside Esprima's character loops, even in a single token."""

    def __init__(self, source: str, handler: Any, budget: Budget) -> None:
        super().__init__(source, handler)
        self.budget = budget
        self.remaining = 256

    def lex(self) -> Any:
        """Slice plain payloads in bulk. Leave all JS escapes and substitutions to Esprima."""
        start = self.index
        quote = self.source[start]
        if self.length - start > MAX_PATH and quote in ("'", '"', "`"):
            end = self.source.find(quote, start + 1)
            if end - start > MAX_PATH:
                value = self.source[start + 1 : end]
                template = quote == "`"
                if not any(
                    c in value for c in ("\\", "\n", "\r", "\u2028", "\u2029")
                ) and (not template or "${" not in value):
                    self.budget.check()
                    self.index = end + 1
                    return RawToken(
                        type=Token.Template if template else Token.StringLiteral,
                        value=value,
                        cooked=value if template else None,
                        head=template,
                        tail=template,
                        octal=False,
                        lineNumber=self.lineNumber,
                        lineStart=self.lineStart,
                        start=start,
                        end=self.index,
                    )
        return super().lex()

    def scanUnicodeCodePointEscape(self) -> str:  # noqa: N802
        # Esprima accumulates an unbounded integer before checking 0x10ffff.
        # Decline excessively padded escapes as well as overlong values.
        if "}" not in self.source[self.index : self.index + 9]:
            raise UnreadableError("Unicode escape limit reached")
        return super().scanUnicodeCodePointEscape()

    def eof(self) -> bool:
        # Count polls, not offsets. Escapes can skip any particular offset.
        self.remaining -= 1
        if not self.remaining:
            self.budget.check()
            self.remaining = 256
        return self.index >= self.length


class BoundedParser(Parser):
    """Check budgets during parsing and skip the regular expression compiler."""

    def __init__(self, source: str, budget: Budget) -> None:
        self.budget = budget
        self.source = source
        super().__init__(source, options={"loc": True})

    def nextToken(self) -> Any:  # noqa: N802 - Esprima parser hook
        self.budget.step()
        # Parser.__init__ reads the first token before returning.
        if not isinstance(self.scanner, BoundedScanner):
            self.scanner = BoundedScanner(self.source, self.errorHandler, self.budget)
        return super().nextToken()

    def nextRegexToken(self) -> Any:  # noqa: N802 - Esprima parser hook
        raise UnreadableError("Regular expression literal")


@dataclass
class Helper:
    """A local function and its lexical environment."""

    node: Any
    scope: ChainMap[str, Any]


@dataclass(eq=False)
class Form:
    """A FormData allocation shared across references, sealed on request use."""

    submitted: bool = False


@dataclass(eq=False)
class Local:
    """A literal allocation shared by aliases. Never update inferred field values."""

    fields: dict[str, Any]
    array: bool = False
    modified: bool = False
    options: bool = False
    bound: bool = False
    aliased: bool = False


def is_data(value: Any) -> bool:
    """Recognize inert results, including literals checked at construction."""
    return value in (DATA, SCALAR, ARRAY_LENGTH, PROJECTION) or isinstance(
        value, (str, int, Local)
    )


class Inspection:
    """Interpret only syntax with known request effects. Never invoke user code."""

    def __init__(self, profile: Profile, budget: Budget) -> None:
        self.profile = profile
        self.budget = budget
        self.requests: list[dict[str, Any]] = []
        self.reason = ""
        self.active: set[int] = set()
        self.pending: set[int] = set()
        self.in_callback = False
        self.line = 0

    def uncertain(self, reason: str) -> None:
        if not self.reason:
            self.reason = reason[0].lower() + reason[1:]
            if self.line:
                self.reason += f" on line {self.line}"

    def bind(self, name: Any, scope: ChainMap[str, Any], value: Any) -> None:
        self.budget.step()
        if name.type in {"ObjectPattern", "ArrayPattern"}:
            if isinstance(value, Local) and value.array:
                value = PROJECTION
            if value not in (UNINITIALIZED, DATA, PROJECTION):
                raise UnreadableError("Destructuring requires response data")
            if name.type == "ObjectPattern":
                for prop in name.properties:
                    if prop.type != "Property" or prop.computed:
                        raise UnreadableError("Dynamic destructuring")
                    if self.property_name(prop) in UNSAFE_KEYS:
                        raise UnreadableError("Prototype or conversion property")
                    self.bind(prop.value, scope, value)
            else:
                for element in name.elements:
                    if element is not None:
                        self.bind(element, scope, value)
            return
        if (
            name.type != "Identifier"
            or name.name in {self.profile.client, "fetch"}
            or name.name in RESERVED_BUILTINS
        ):
            raise UnreadableError("Unsupported binding")
        if isinstance(value, Local):
            if value.bound:
                if value.options:
                    raise UnreadableError("Aliased request options")
                value.aliased = True
            value.bound = True
        scope[name.name] = value

    def string(self, value: Any) -> str:
        if type(value) is int:
            return str(value)
        return value if isinstance(value, str) else UNKNOWN

    def visit(self, n: Any, scope: ChainMap[str, Any]) -> Any:
        self.budget.step()
        if n is None:
            return None
        previous = self.line
        self.line = n.loc.start.line
        try:
            return self.expression(n, scope)
        except UnreadableError as exc:
            self.uncertain(str(exc))
            raise
        finally:
            self.line = previous

    def expression(self, n: Any, scope: ChainMap[str, Any]) -> Any:
        """Walk one node with its location active for diagnostics."""
        kind = n.type
        if kind in {"Program", "BlockStatement"}:
            local = scope.new_child()
            for item in n.body:
                # Reserve lexical names before walking initializers so an outer
                # constant cannot be substituted for a shadowed name.
                if item.type == "VariableDeclaration":
                    for decl in item.declarations:
                        self.bind(decl.id, local, UNINITIALIZED)
                elif item.type == "FunctionDeclaration":
                    self.bind(item.id, local, self.helper(item, local))
            for item in n.body:
                if item.type != "FunctionDeclaration":
                    try:
                        self.visit(item, local)
                    except UnreadableError:
                        # visit has permanently marked the reading incomplete.
                        # Keep later sites for the reviewer, within the same budget.
                        self.budget.check()
        elif kind == "ExpressionStatement":
            expr = n.expression
            if expr.type == "ArrowFunctionExpression" and not expr.params:
                self.visit(expr.body, scope.new_child())
            else:
                self.visit(expr, scope)
        elif kind == "VariableDeclaration":
            if n.kind not in {"const", "let"}:
                raise UnreadableError("Unsupported binding")
            for decl in n.declarations:
                value = self.visit(decl.init, scope)
                # A loop, branch or closure may change a let before any use.
                self.bind(decl.id, scope, MUTABLE if n.kind == "let" else value)
        elif kind == "ReturnStatement":
            return self.visit(n.argument, scope)
        elif kind == "ChainExpression":
            return self.visit(n.expression, scope)
        elif kind == "AwaitExpression":
            value = self.visit(n.argument, scope)
            return value if value is FETCH_RESPONSE or is_data(value) else None
        elif kind == "Literal":
            if type(n.value) is int and abs(n.value) < 2**53:
                return n.value
            return n.value if isinstance(n.value, str) else SCALAR
        elif kind == "Identifier":
            if n.name in {
                self.profile.client,
                "fetch",
                "Function",
                "eval",
                "globalThis",
                "this",
            }:
                self.uncertain("Indirect client or dynamic code")
            if self.in_callback and n.name not in scope:
                self.uncertain("Unknown callback capture")
            value = scope.get(n.name, EXTERNAL)
            if isinstance(value, Helper):
                self.uncertain("Indirect helper")
            return value
        elif kind == "AssignmentExpression" and n.operator == "=":
            return self.assign(n, scope)
        elif kind == "BinaryExpression":
            left, right = self.visit(n.left, scope), self.visit(n.right, scope)
            if n.operator == "+":
                if type(left) is int and type(right) is int:
                    total = left + right
                    return total if abs(total) < 2**53 else None
                if not isinstance(left, str) and not isinstance(right, str):
                    return SCALAR if is_data(left) and is_data(right) else None
                result = self.string(left) + self.string(right)
                if len(result) > MAX_PATH:
                    raise UnreadableError("String limit reached")
                return result
            if is_data(left) and is_data(right):
                return SCALAR
        elif kind == "TemplateLiteral":
            if not n.expressions:
                return n.quasis[0].value.cooked
            parts = [n.quasis[0].value.cooked]
            for expr, quasi in zip(n.expressions, n.quasis[1:], strict=True):
                parts.extend([self.string(self.visit(expr, scope)), quasi.value.cooked])
            if sum(map(len, parts)) > MAX_PATH:
                raise UnreadableError("String limit reached")
            return "".join(parts)
        elif kind == "CallExpression":
            return self.call(n, scope)
        elif kind == "NewExpression":
            if n.callee.type == "Identifier" and n.callee.name != self.profile.client:
                if n.callee.name == "FormData" and not n.arguments:
                    return Form()
                if n.callee.name == "Blob" and len(n.arguments) <= 2:
                    self.pure_call(n.arguments, scope)
                    return BLOB
            raise UnreadableError("Unsupported constructor")
        elif kind in {"FunctionExpression", "ArrowFunctionExpression"}:
            if kind == "FunctionExpression" and n.id is not None:
                raise UnreadableError("Named function expression")
            return self.helper(n, scope)
        elif kind == "ObjectExpression":
            return self.object_fields(n, scope)
        elif kind == "ArrayExpression":
            elements = {
                str(i): self.visit(item, scope) for i, item in enumerate(n.elements)
            }
            if not all(
                is_data(item) or item is FETCH_RESPONSE for item in elements.values()
            ):
                raise UnreadableError("Unknown array element")
            return Local(elements, array=True)
        elif kind == "IfStatement":
            for child in (n.test, n.consequent, n.alternate):
                self.visit(child, scope)
        elif kind == "ConditionalExpression":
            self.visit(n.test, scope)
            yes, no = self.visit(n.consequent, scope), self.visit(n.alternate, scope)
            if is_data(yes) and is_data(no):
                return PROJECTION
        elif kind == "UnaryExpression" and n.operator in {
            "!",
            "typeof",
            "void",
            "+",
            "-",
            "~",
        }:
            if is_data(self.visit(n.argument, scope)):
                return SCALAR
        elif kind == "SequenceExpression":
            value = None
            for expression in n.expressions:
                value = self.visit(expression, scope)
            return value
        elif kind == "SwitchStatement":
            self.visit(n.discriminant, scope)
            # Cases share lexical bindings. A declaration requires scope analysis
            # across fallthrough edges that the block visitor does not model.
            for case in n.cases:
                self.visit(case.test, scope)
                for statement in case.consequent:
                    if statement.type in {"VariableDeclaration", "FunctionDeclaration"}:
                        raise UnreadableError("Switch-scoped declaration")
                    self.visit(statement, scope)
        elif kind == "LogicalExpression":
            left, right = self.visit(n.left, scope), self.visit(n.right, scope)
            if (
                left is DATA
                and n.operator in {"||", "??"}
                and n.right.type == "ArrayExpression"
                and not n.right.elements
            ):
                # The empty fallback contributes no elements to a loop.
                return DATA
            if is_data(left) and is_data(right):
                return PROJECTION
        elif kind in {"WhileStatement", "DoWhileStatement"}:
            self.visit(n.test, scope)
            self.visit(n.body, scope)
        elif kind == "ForStatement":
            local = scope.new_child()
            if n.init:
                if n.init.type != "VariableDeclaration" or n.init.kind != "let":
                    raise UnreadableError("Unsupported loop initializer")
                for decl in n.init.declarations:
                    self.visit(decl.init, scope)
                    self.bind(decl.id, local, None)
            self.visit(n.test, local)
            self.visit(n.body, local)
            if n.update and not (
                n.update.type == "UpdateExpression"
                and n.update.argument.type == "Identifier"
                and n.update.argument.name in local.maps[0]
            ):
                self.visit(n.update, local)
        elif kind == "TryStatement":
            self.visit(n.block, scope)
            if n.handler:
                local = scope.new_child()
                if n.handler.param:
                    self.bind(n.handler.param, local, CAUGHT)
                self.visit(n.handler.body, local)
            self.visit(n.finalizer, scope)
        elif kind == "ForOfStatement":
            if n.left.type != "VariableDeclaration" or n.left.kind != "const":
                raise UnreadableError("Unsupported loop binding")
            items = self.visit(n.right, scope)
            local = scope.new_child()
            element = DATA if items is DATA else PROJECTION if is_data(items) else None
            self.bind(n.left.declarations[0].id, local, element)
            self.visit(n.body, local)
        elif kind == "MemberExpression":
            receiver = self.visit(n.object, scope)
            key = self.visit(n.property, scope) if n.computed else n.property.name
            if isinstance(key, str) and key in UNSAFE_KEYS:
                raise UnreadableError("Prototype or conversion property")
            if n.computed and (not is_data(receiver) or type(key) is not int):
                self.uncertain("Unknown computed member")
                return None
            if receiver is DATA or receiver is FETCH_RESPONSE:
                return DATA
            if isinstance(receiver, Local) and receiver.array and key == "length":
                return ARRAY_LENGTH
            if is_data(receiver):
                return PROJECTION
        elif kind not in {"EmptyStatement", "BreakStatement", "ContinueStatement"}:
            self.uncertain("Unsupported JavaScript expression")
        return None

    def helper(self, node: Any, scope: ChainMap[str, Any]) -> Helper:
        self.pending.add(id(node))
        return Helper(node, scope)

    def modify(self, target: Local) -> None:
        """Invalidate the literal for request use, in either visitation order."""
        if target.options:
            raise UnreadableError("Request options mutation")
        target.modified = True

    def assign(self, node: Any, scope: ChainMap[str, Any]) -> Any:
        """Only direct local bindings confer permission to write a property."""
        lhs = node.left
        if lhs.type == "Identifier" and scope.get(lhs.name) is MUTABLE:
            self.visit(node.right, scope)
            return MUTABLE
        if lhs.type != "MemberExpression" or lhs.object.type != "Identifier":
            raise UnreadableError("Indirect assignment")
        target = self.visit(lhs.object, scope)
        if not isinstance(target, Local):
            raise UnreadableError("Nonlocal property write")
        key = self.visit(lhs.property, scope) if lhs.computed else lhs.property.name
        if isinstance(key, str):
            if key in UNSAFE_KEYS or UNKNOWN in key:
                raise UnreadableError("Unsafe property key")
        elif type(key) is not int and key not in (DATA, ARRAY_LENGTH):
            raise UnreadableError("Unknown property key")
        self.modify(target)
        value = self.visit(node.right, scope)
        if not is_data(value):
            raise UnreadableError("Unknown property value")
        return value

    def check_headers(self, headers: Any) -> None:
        """Check names in both a header record and a list of name/value pairs."""
        if not isinstance(headers, Local):
            self.uncertain("Unknown request headers")
            return
        for key, entry in headers.fields.items():
            self.budget.step()
            name: Any = key
            if headers.array:
                if not isinstance(entry, Local) or not entry.array:
                    self.uncertain("Unknown header pair")
                    return
                name = entry.fields.get("0")
            if not isinstance(name, str) or len(name) > MAX_PATH or UNKNOWN in name:
                self.uncertain("Unknown header name")
            elif name.strip().lower() in METHOD_OVERRIDE_HEADERS:
                self.uncertain("HTTP method override")

    def request_options(
        self, value: Any, *, method: str | None = None, allow_external: bool = False
    ) -> None:
        """Check every use. The same object may be a query and later be headers."""
        self.budget.step()
        if value is EXTERNAL and not allow_external:
            self.uncertain("Unknown request option")
        if value is PROJECTION:
            raise UnreadableError("Indirect request options")
        if isinstance(value, Form):
            value.submitted = True
        if isinstance(value, Local):
            if value.modified or value.aliased:
                raise UnreadableError("Modified or aliased request options")
            value.options = True
            for key, child in value.fields.items():
                # Only a top-level option confers permission on its descendants.
                allowed = allow_external
                if method is not None:
                    if key == "headers":
                        self.check_headers(child)
                    allowed = key == "query" or (
                        key == "body" and bool(method) and method not in READ_METHODS
                    )
                self.request_options(child, allow_external=allowed)

    @staticmethod
    def property_name(prop: Any) -> str:
        """Read a noncomputed object literal or pattern key."""
        return prop.key.name if prop.key.type == "Identifier" else str(prop.key.value)

    def object_fields(self, node: Any, scope: ChainMap[str, Any]) -> Local:
        values = {}
        for prop in node.properties:
            if (
                prop.type != "Property"
                or prop.kind != "init"
                or prop.computed
                or prop.method
            ):
                raise UnreadableError("Dynamic object properties")
            key = self.property_name(prop)
            if key in UNSAFE_KEYS or key in values:
                raise UnreadableError("Ambiguous object properties")
            value = values[key] = self.visit(prop.value, scope)
            if value is UNDEFINED and key == "query":
                continue
            if key == "body" and (isinstance(value, Form) or value is BLOB):
                continue
            if value is not EXTERNAL and not is_data(value):
                self.uncertain(
                    "Unknown HTTP method"
                    if key == "method"
                    else "Unknown object property"
                )
        return Local(values)

    def invoke(self, helper: Helper, args: list[Any]) -> Any:
        """Inspect the body with lexical capture and bounded specialization."""
        fn = helper.node
        if id(fn) in self.active or len(args) > len(fn.params):
            raise UnreadableError("Helper arguments or recursion")
        self.pending.discard(id(fn))
        self.active.add(id(fn))
        local = helper.scope.new_child()
        try:
            for index, param in enumerate(fn.params):
                arg = args[index] if index < len(args) else UNDEFINED
                self.bind(param, local, arg)
            return self.visit(fn.body, local)
        finally:
            self.active.remove(id(fn))

    def data_method(
        self, prop: str, arguments: list[Any], scope: ChainMap[str, Any], receiver: Any
    ) -> Any:
        """Check each argument, including the body of callbacks on response data."""
        for index, arg in enumerate(arguments):
            if (index == 0 and prop in CALLBACK_METHODS) or (
                index == 1
                and prop in {"replace", "replaceAll"}
                and arg.type != "Literal"
            ):
                if self.pure_global(arg, scope) or (
                    arg.type == "MemberExpression"
                    and not arg.computed
                    and arg.object.type == "Identifier"
                    and arg.object.name == "Number"
                    and "Number" not in scope
                    and self.profile.client != "Number"
                    and arg.property.name in PURE_STATICS["Number"]
                ):
                    continue
                callback = (
                    scope.get(arg.name)
                    if arg.type == "Identifier"
                    else self.visit(arg, scope)
                )
                if not isinstance(callback, Helper):
                    raise UnreadableError("Unknown response callback")
                outer_callback = self.in_callback
                self.in_callback = True
                item = (
                    DATA
                    if receiver is DATA and prop not in {"reduce", "reduceRight"}
                    else PROJECTION
                )
                self.invoke(callback, [item] * len(callback.node.params))
                self.in_callback = outer_callback
            else:
                value = self.visit(arg, scope)
                if not is_data(value):
                    raise UnreadableError("Unknown method argument")
        if receiver is DATA and prop in {
            "filter",
            "slice",
            "find",
            "at",
            "sort",
            "reverse",
        }:
            return DATA
        if prop in {
            "map",
            "flatMap",
            "flat",
            "filter",
            "slice",
            "split",
            "concat",
            "toReversed",
        }:
            # Fresh results may contain aliases. Keep them out of options, but
            # allow in-place sorting and reversal of the result itself.
            return Local({}, array=True, modified=True)
        return PROJECTION

    def pure_global(self, node: Any, scope: ChainMap[str, Any]) -> bool:
        """Recognize only direct references to unbound global functions."""
        return (
            node.type == "Identifier"
            and node.name in PURE_GLOBALS
            and node.name != self.profile.client
            and node.name not in scope
        )

    def pure_call(
        self, arguments: list[Any], scope: ChainMap[str, Any], *, string: bool = False
    ) -> Any:
        """Inspect every argument without invoking conversions or trusting aliases."""
        for arg in arguments:
            value = self.visit(arg, scope)
            if not is_data(value) and not (string and value is CAUGHT):
                raise UnreadableError("Unknown built-in argument")
        return SCALAR

    def call(self, n: Any, scope: ChainMap[str, Any]) -> Any:
        callee = n.callee
        member = callee.type == "MemberExpression" and not callee.computed
        prop = callee.property.name if member else ""
        receiver = callee.object if member else None
        name = receiver.name if receiver and receiver.type == "Identifier" else None
        if callee.type == "MemberExpression" and callee.computed:
            self.uncertain("Computed call")
            return None
        if self.pure_global(callee, scope):
            return self.pure_call(n.arguments, scope, string=callee.name == "String")
        if member and name != self.profile.client:
            if name in PURE_STATICS and name not in scope:
                # Reject revivers and replacers, even if they look like data.
                if prop in PURE_STATICS[name] and (
                    name != "JSON" or len(n.arguments) == 1
                ):
                    result = self.pure_call(n.arguments, scope)
                    if name == "Object" or (name == "JSON" and prop == "parse"):
                        return PROJECTION
                    return result
            elif name == "Promise" and name not in scope:
                if (
                    prop == "all"
                    and len(n.arguments) == 1
                    and n.arguments[0].type == "ArrayExpression"
                    and isinstance(self.visit(n.arguments[0], scope), Local)
                ):
                    return PROJECTION
            else:
                value = self.visit(receiver, scope)
                if (
                    isinstance(value, Form)
                    and prop == "append"
                    and len(n.arguments) in (2, 3)
                ):
                    for index, arg in enumerate(n.arguments):
                        part = self.visit(arg, scope)
                        if not is_data(part) and not (index == 1 and part is BLOB):
                            raise UnreadableError("Unknown form argument")
                    if value.submitted:
                        raise UnreadableError("Request body mutation")
                    return UNDEFINED
                if (
                    value is FETCH_RESPONSE
                    and prop in {"json", "text"}
                    and not n.arguments
                ):
                    return DATA
                array = isinstance(value, Local) and value.array
                if value is PROJECTION and prop in {"reverse", "sort"}:
                    raise UnreadableError("Indirect array mutation")
                if array and prop in {"push", "reverse", "sort"}:
                    self.modify(value)
                    return self.data_method(prop, n.arguments, scope, value)
                if (
                    array
                    or value in (DATA, PROJECTION, SCALAR)
                    or isinstance(value, str)
                ) and prop in CALLBACK_METHODS | DATA_METHODS:
                    return self.data_method(prop, n.arguments, scope, value)
            self.uncertain("Unknown member call")
            return None

        args = [self.visit(arg, scope) for arg in n.arguments]
        if callee.type == "Identifier" and isinstance(
            helper := scope.get(callee.name), Helper
        ):
            if any(
                arg not in (EXTERNAL, UNDEFINED, BLOB)
                and not isinstance(arg, Form)
                and not is_data(arg)
                for arg in args
            ):
                raise UnreadableError("Unknown helper argument")
            value = self.invoke(helper, args)
            return value if value in (DATA, PROJECTION, SCALAR) else None
        if self.in_callback:
            self.uncertain("Response callback uses the client")
        path: Any = None
        method: Any = None
        option_trees: list[Any] = []
        if (
            callee.type == "Identifier"
            and callee.name == "fetch"
            and self.profile.fetch
        ):
            options = args[1] if len(args) == 2 else Local({})
            if len(args) in (1, 2) and isinstance(options, Local) and not options.array:
                option_trees = [options]
                path = args[0]
                method = options.fields.get(
                    "method", "GET" if isinstance(path, str) else None
                )
        elif (
            callee.type == "MemberExpression"
            and not callee.computed
            and callee.object.type == "Identifier"
            and callee.object.name == self.profile.client
        ):
            prop = callee.property.name
            if (
                prop == "request"
                and self.profile.request
                and len(args) == 1
                and isinstance(args[0], Local)
                and not args[0].array
            ):
                option_trees = args
                fields = args[0].fields
                method = fields.get("method", self.profile.request_default)
                keys = [k for k in self.profile.path_keys if k in fields]
                if len(keys) == 1:
                    path = fields[keys[0]]
            elif self.profile.verbs and prop in VERB_MEMBERS and args:
                option_trees = args[1:]
                method, path = prop.upper(), args[0]
            else:
                self.uncertain("Unknown client call")
                return
        else:
            self.uncertain("Indirect or unknown function call")
            return
        method = (
            method.upper()
            if isinstance(method, str)
            and len(method) <= 32
            and method.isascii()
            and method.isalpha()
            else ""
        )
        if not method:
            self.uncertain("Unknown HTTP method")
        for tree in option_trees:
            self.request_options(tree, method=method)
        path = self.string(path)
        # Exclude query strings and fragments from the approval and audit.
        if len(path) > MAX_PATH or any(not c.isprintable() for c in path):
            raise UnreadableError("Invalid request path")
        parsed = urlsplit(path)
        # URL parsers can reinterpret a host, a backslash or a dot segment.
        # Avoid asserting a sensitive-path prefix for a noncanonical target.
        absolute = bool(parsed.scheme)
        supported_url = (
            callee.type == "Identifier"
            and parsed.scheme in {"http", "https"}
            and bool(parsed.hostname)
            and UNKNOWN not in parsed.netloc
        )
        canonical = (
            path == path.strip()
            and "\\" not in path
            and not path.startswith("//")
            and not any(
                segment.replace("%2e", ".") in {".", ".."}
                for segment in parsed.path.lower().split("/")
            )
            and (not absolute or supported_url)
        )
        path = (
            (parsed.path or ("/" if supported_url else UNKNOWN))
            if canonical
            else UNKNOWN
        )
        resolved = bool(method and path.startswith("/") and not absolute)
        if supported_url:
            self.uncertain("Unverified fetch origin")
        request = {"method": method or "?", "path": path, "resolved": resolved}
        # Different helper invocations may share both the AST node and path.
        if len(self.requests) >= MAX_REQUESTS:
            raise UnreadableError("Request limit reached")
        self.requests.append(request)
        if not resolved:
            self.uncertain("Unknown request target")
        return FETCH_RESPONSE if callee.type == "Identifier" else DATA


def inspect_code(code: str, profile: Profile) -> dict[str, Any]:
    """Extract potential requests without evaluating the submitted program."""
    budget = Budget()
    inspection = Inspection(profile, budget)
    try:
        if profile.language != "javascript":
            raise UnreadableError("Unsupported language")
        if not isinstance(code, str) or len(code) > MAX_SOURCE:
            raise UnreadableError("Invalid or oversized source")
        root = BoundedParser(code, budget).parseModule()
        inspection.visit(root, ChainMap())
        budget.step()
        if inspection.pending:
            inspection.uncertain("Unverified helper call sites")
        if not inspection.requests:
            inspection.uncertain("No recognized requests")
    except UnreadableError as exc:
        inspection.uncertain(str(exc))
    except Error as exc:
        inspection.line = exc.lineNumber or 0
        inspection.uncertain("Invalid or unsupported syntax")
    except (RecursionError, ValueError, IndexError, TypeError, OverflowError):
        inspection.uncertain("Invalid or unsupported syntax")
    return {
        "requests": inspection.requests,
        "complete": not inspection.reason,
        "reason": inspection.reason,
    }


def code_binding(code: str, profile: Profile) -> dict[str, Any]:
    """Build the trusted CEL binding for one tool call."""
    result = inspect_code(code, profile)
    read = result["complete"] and all(
        r["resolved"] and r["method"] in READ_METHODS for r in result["requests"]
    )
    return {**result, "read_only": read, "writes": not read}

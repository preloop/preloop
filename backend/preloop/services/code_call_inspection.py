"""Bounded static inspection of JavaScript submitted to an MCP execute tool."""

from __future__ import annotations

from collections import ChainMap
from dataclasses import dataclass
from time import thread_time
from typing import Any
from urllib.parse import urlsplit

from esprima.error_handler import Error
from esprima.parser import Parser

MAX_SOURCE = 8192
MAX_STEPS = 4096
MAX_PATH = 1024
MAX_REQUESTS = 64
MAX_SECONDS = 0.25
UNKNOWN = "{…}"
# A field or element of a JSON response has unknown content, but no client.
DATA = object()
UNINITIALIZED = object()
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
RESERVED_BUILTINS = PURE_GLOBALS | PURE_STATICS.keys() | {"Promise"}
DATA_METHODS = {"slice", "join", "includes", "trim", "toLowerCase", "toUpperCase"}
READ_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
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
        if self.left < 0 or thread_time() >= self.deadline:
            raise UnreadableError("Inspection limit reached")


class BoundedParser(Parser):
    """Check budgets during parsing and skip the regular expression compiler."""

    def __init__(self, source: str, budget: Budget) -> None:
        self.budget = budget
        super().__init__(source)

    def nextToken(self) -> Any:  # noqa: N802 - Esprima parser hook
        self.budget.step()
        return super().nextToken()

    def nextRegexToken(self) -> Any:  # noqa: N802 - Esprima parser hook
        raise UnreadableError("Regular expression literal")


@dataclass
class Helper:
    """A local function and its lexical environment."""

    node: Any
    scope: ChainMap[str, Any]


class Inspection:
    """Interpret only syntax with known request effects. Never invoke user code."""

    def __init__(self, profile: Profile, budget: Budget) -> None:
        self.profile = profile
        self.budget = budget
        self.requests: list[dict[str, Any]] = []
        self.sites: set[tuple[int, str, str]] = set()
        self.reason = ""
        self.active: set[int] = set()
        self.pending: set[int] = set()
        self.in_callback = False

    def uncertain(self, reason: str) -> None:
        if not self.reason:
            self.reason = reason

    def bind(self, name: Any, scope: ChainMap[str, Any], value: Any) -> None:
        self.budget.step()
        if name.type in {"ObjectPattern", "ArrayPattern"}:
            if value is not UNINITIALIZED and value is not DATA:
                raise UnreadableError("Destructuring requires response data")
            if name.type == "ObjectPattern":
                for prop in name.properties:
                    if prop.type != "Property" or prop.computed:
                        raise UnreadableError("Dynamic destructuring")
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
        scope[name.name] = value

    def string(self, value: Any) -> str:
        if type(value) is int:
            return str(value)
        return value if isinstance(value, str) else UNKNOWN

    def visit(self, n: Any, scope: ChainMap[str, Any]) -> Any:
        self.budget.step()
        if n is None:
            return None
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
                    self.visit(item, local)
        elif kind == "ExpressionStatement":
            expr = n.expression
            if expr.type == "ArrowFunctionExpression" and not expr.params:
                self.visit(expr.body, scope.new_child())
            else:
                self.visit(expr, scope)
        elif kind == "VariableDeclaration":
            if n.kind != "const":
                raise UnreadableError("Mutable binding")
            for decl in n.declarations:
                value = self.visit(decl.init, scope)
                self.bind(decl.id, scope, value)
        elif kind == "ReturnStatement":
            return self.visit(n.argument, scope)
        elif kind == "ChainExpression":
            return self.visit(n.expression, scope)
        elif kind == "AwaitExpression":
            value = self.visit(n.argument, scope)
            return value if value is DATA or isinstance(value, (str, int)) else None
        elif kind == "Literal":
            if type(n.value) is int and abs(n.value) < 2**53:
                return n.value
            return n.value if isinstance(n.value, str) else None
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
            value = scope.get(n.name)
            if isinstance(value, Helper):
                self.uncertain("Indirect helper")
            return value
        elif kind == "BinaryExpression":
            left, right = self.visit(n.left, scope), self.visit(n.right, scope)
            if n.operator == "+":
                if type(left) is int and type(right) is int:
                    total = left + right
                    return total if abs(total) < 2**53 else None
                if not isinstance(left, str) and not isinstance(right, str):
                    return None
                result = self.string(left) + self.string(right)
                if len(result) > MAX_PATH:
                    raise UnreadableError("String limit reached")
                return result
        elif kind == "TemplateLiteral":
            parts = [n.quasis[0].value.cooked]
            for expr, quasi in zip(n.expressions, n.quasis[1:], strict=True):
                parts.extend([self.string(self.visit(expr, scope)), quasi.value.cooked])
            if sum(map(len, parts)) > MAX_PATH:
                raise UnreadableError("String limit reached")
            return "".join(parts)
        elif kind == "CallExpression":
            return self.call(n, scope)
        elif kind in {"FunctionExpression", "ArrowFunctionExpression"}:
            if kind == "FunctionExpression" and n.id is not None:
                raise UnreadableError("Named function expression")
            return self.helper(n, scope)
        elif kind == "ObjectExpression":
            return self.object_fields(n, scope)
        elif kind == "ArrayExpression":
            elements = [self.visit(item, scope) for item in n.elements]
            if all(item is DATA or isinstance(item, (str, int)) for item in elements):
                return DATA
        elif kind == "IfStatement":
            for child in (n.test, n.consequent, n.alternate):
                self.visit(child, scope)
        elif kind == "ConditionalExpression":
            for child in (n.test, n.consequent, n.alternate):
                self.visit(child, scope)
        elif kind == "UnaryExpression" and n.operator in {
            "!",
            "typeof",
            "void",
            "+",
            "-",
            "~",
        }:
            self.visit(n.argument, scope)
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
            self.visit(n.left, scope)
            self.visit(n.right, scope)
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
                    self.bind(n.handler.param, local, None)
                self.visit(n.handler.body, local)
            self.visit(n.finalizer, scope)
        elif kind == "ForOfStatement":
            if n.left.type != "VariableDeclaration" or n.left.kind != "const":
                raise UnreadableError("Unsupported loop binding")
            items = self.visit(n.right, scope)
            local = scope.new_child()
            self.bind(n.left.declarations[0].id, local, DATA if items is DATA else None)
            self.visit(n.body, local)
        elif kind == "MemberExpression":
            receiver = self.visit(n.object, scope)
            if n.computed:
                key = self.visit(n.property, scope)
                if receiver is not DATA or type(key) is not int:
                    self.uncertain("Unknown computed member")
                    return None
            if receiver is DATA:
                if not n.computed and n.property.name in {
                    "__proto__",
                    "prototype",
                    "constructor",
                }:
                    raise UnreadableError("Prototype access")
                return DATA
        elif kind not in {"EmptyStatement", "BreakStatement", "ContinueStatement"}:
            self.uncertain("Unsupported JavaScript expression")
        return None

    def helper(self, node: Any, scope: ChainMap[str, Any]) -> Helper:
        self.pending.add(id(node))
        return Helper(node, scope)

    def object_fields(self, node: Any, scope: ChainMap[str, Any]) -> dict[str, Any]:
        values = {}
        for prop in node.properties:
            if (
                prop.type != "Property"
                or prop.kind != "init"
                or prop.computed
                or prop.method
            ):
                raise UnreadableError("Dynamic object properties")
            key = prop.key.name if prop.key.type == "Identifier" else prop.key.value
            if key in {"__proto__", "then", "toString", "valueOf"} or key in values:
                raise UnreadableError("Ambiguous object properties")
            values[key] = self.visit(prop.value, scope)
        return values

    def invoke(self, helper: Helper, args: list[Any]) -> Any:
        """Inspect the body with lexical capture and bounded specialization."""
        fn = helper.node
        if id(fn) in self.active or len(args) != len(fn.params):
            raise UnreadableError("Helper arguments or recursion")
        self.pending.discard(id(fn))
        self.active.add(id(fn))
        local = helper.scope.new_child()
        for param, arg in zip(fn.params, args, strict=True):
            self.bind(param, local, arg)
        value = self.visit(fn.body, local)
        self.active.remove(id(fn))
        return value

    def data_method(
        self, prop: str, arguments: list[Any], scope: ChainMap[str, Any]
    ) -> Any:
        """Check each argument, including the body of callbacks on response data."""
        for index, arg in enumerate(arguments):
            if (index == 0 and prop in CALLBACK_METHODS) or (
                index == 1
                and prop in {"replace", "replaceAll"}
                and arg.type != "Literal"
            ):
                if self.pure_global(arg, scope):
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
                self.invoke(callback, [DATA] * len(callback.node.params))
                self.in_callback = outer_callback
            else:
                value = self.visit(arg, scope)
                if value is not DATA and not isinstance(value, (str, int)):
                    raise UnreadableError("Unknown method argument")
        return DATA

    def pure_global(self, node: Any, scope: ChainMap[str, Any]) -> bool:
        """Recognize only direct references to unbound global functions."""
        return (
            node.type == "Identifier"
            and node.name in PURE_GLOBALS
            and node.name != self.profile.client
            and node.name not in scope
        )

    def pure_call(self, arguments: list[Any], scope: ChainMap[str, Any]) -> Any:
        """Inspect every argument without invoking conversions or trusting aliases."""
        for arg in arguments:
            value = self.visit(arg, scope)
            if (
                value is not DATA
                and not isinstance(value, (str, int))
                and arg.type != "Literal"
            ):
                raise UnreadableError("Unknown built-in argument")
        return DATA

    def call(self, n: Any, scope: ChainMap[str, Any]) -> Any:
        callee = n.callee
        member = callee.type == "MemberExpression" and not callee.computed
        prop = callee.property.name if member else ""
        receiver = callee.object if member else None
        name = receiver.name if receiver and receiver.type == "Identifier" else None
        if self.pure_global(callee, scope):
            return self.pure_call(n.arguments, scope)
        if member and name != self.profile.client:
            if name in PURE_STATICS and name not in scope:
                # Reject revivers and replacers, even if they look like data.
                if prop in PURE_STATICS[name] and (
                    name != "JSON" or len(n.arguments) == 1
                ):
                    return self.pure_call(n.arguments, scope)
            elif name == "Promise" and name not in scope:
                if (
                    prop == "all"
                    and len(n.arguments) == 1
                    and n.arguments[0].type == "ArrayExpression"
                    and self.visit(n.arguments[0], scope) is DATA
                ):
                    return DATA
            elif self.visit(
                receiver, scope
            ) is DATA and prop in CALLBACK_METHODS | DATA_METHODS | {
                "replace",
                "replaceAll",
            }:
                return self.data_method(prop, n.arguments, scope)
            self.uncertain("Unknown member call")
            return None

        args = [self.visit(arg, scope) for arg in n.arguments]
        if callee.type == "Identifier" and isinstance(
            helper := scope.get(callee.name), Helper
        ):
            if any(
                arg is not DATA
                and (
                    not isinstance(arg, (str, int))
                    or (isinstance(arg, str) and UNKNOWN in arg)
                )
                for arg in args
            ):
                raise UnreadableError("Unknown helper argument")
            value = self.invoke(helper, args)
            return DATA if value is DATA else None
        if self.in_callback:
            self.uncertain("Response callback uses the client")
        path: Any = None
        method: Any = None
        if (
            callee.type == "Identifier"
            and callee.name == "fetch"
            and self.profile.fetch
        ):
            options = args[1] if len(args) == 2 else {}
            if len(args) in (1, 2) and isinstance(options, dict):
                path = args[0]
                method = options.get("method", "GET" if isinstance(path, str) else None)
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
                and isinstance(args[0], dict)
            ):
                options = args[0]
                method = options.get("method", self.profile.request_default)
                keys = [k for k in self.profile.path_keys if k in options]
                if len(keys) == 1:
                    path = options[keys[0]]
            elif self.profile.verbs and prop in VERB_MEMBERS and args:
                method, path = prop.upper(), args[0]
            else:
                self.uncertain("Unknown client call")
                return
        else:
            self.uncertain("Indirect or unknown function call")
            return
        method = (
            method.upper()
            if isinstance(method, str) and method.isascii() and method.isalpha()
            else ""
        )
        if not method:
            self.uncertain("Unknown HTTP method")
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
        site = (id(n), request["method"], path)
        if site not in self.sites:
            if len(self.sites) >= MAX_REQUESTS:
                raise UnreadableError("Request limit reached")
            self.sites.add(site)
            self.requests.append(request)
        if not resolved:
            self.uncertain("Unknown request target")
        return DATA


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
    except (Error, RecursionError, ValueError, IndexError, TypeError, OverflowError):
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

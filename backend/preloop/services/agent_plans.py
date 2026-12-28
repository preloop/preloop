"""Write plans for the Preloop agent, and the rules that decide their lane.

A change the agent asks for goes one of three ways:

* **directly**, only for the small curated set in ``DIRECT``, only when the
  person named the action and one target in their own message, and only while
  the operator's switch is on;
* **to a review card**, for every other change the person may make that the
  server can preview from its own read of the object;
* **to the console form**, when the change needs a value the person did not
  type, would alter what the agent itself may do, cannot be read first, or
  has an effect the server cannot state in full: a delete, a deactivation,
  and any flow field that decides what a run does.

The curated builders lock and recheck the object they change. The generic
builder draws a plain before and after from the object's own reviewed read
and always waits for a card.
"""

import os
import re
import unicodedata
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any
from uuid import UUID

from fastmcp.exceptions import ToolError
from pydantic import ValidationError
from sqlalchemy.orm import Session

from preloop.models.crud import (
    crud_flow,
    crud_role,
    crud_team,
    crud_user,
    flow_conversation,
)
from preloop.plugins.account_hooks import VISIBLE_FLOW, filter_viewable
from preloop.schemas.invitation import InvitationCreate
from preloop.services import agent_reads
from preloop.services.action_catalogue import definitions
from preloop.services.agent_guard import (
    ADDRESS_KIND,
    CREDENTIAL_KIND,
    EMAIL_KIND,
    MONEY_KIND,
    PEOPLE_KIND,
    Change,
    Effect,
    FormRequiredError,
)
from preloop.services.agent_holds import Projection, WritePlan, digest
from preloop.services.operation_classifier import (
    CORE_ROUTES,
    Manifest,
    Operation,
    ReadKind,
)
from preloop.services.operation_classifier import OperationClass as Kind

FLOW = CORE_ROUTES["GET", "/api/v1/flows/{flow_id}"][0]
INVITATIONS = CORE_ROUTES["GET", "/api/v1/invitations"][0]
UPDATE_FLOW = CORE_ROUTES["PUT", "/api/v1/flows/{flow_id}"][0]
RETIRE_FLOW = CORE_ROUTES["POST", "/api/v1/flows/{flow_id}/retire"][0]
INVITE = CORE_ROUTES["POST", "/api/v1/invitations"][0]
COMMENT = CORE_ROUTES["POST", "/api/v1/issues/{issue_id}/comments"][0]
# The only fields of a flow the agent may propose on a card. Everything else
# decides what a run does or reaches (its prompt, agent settings, repository
# and setup commands, tools, model, triggers) and is edited in the console.
FLOW_CARD_FIELDS = frozenset({"name", "description", "schedule_config", "is_enabled"})

# Curated actions with a hand-written, locking write plan.
BUILDERS = frozenset({"flow.pause", "flow.resume", "flow.retire", "person.invite"})
# The only actions that may run without a card: ordinary, undoable, inside
# Preloop, and with an inverse this server can run.
DIRECT = frozenset({"flow.pause", "flow.resume"})
PERSON = "person"
AGENT = "agent"


@dataclass(frozen=True)
class Limits:
    """Bounds of one turn and one day. The broker stops at each number."""

    tools: int = 30
    # A setup question with a gap needs eleven: reading the message, two
    # searches, a verdict, a search and a verdict for the gap, finding an
    # operation, two reads, the steps and the answer. The rest is for a call
    # the server sends back. The last one always answers.
    model_requests: int = 16
    read_bytes: int = agent_reads.MAX_TURN_BYTES
    direct_writes: int = 3
    cards: int = 3
    daily_changes: int = 200


LIMITS = Limits()


def direct_writes_enabled() -> bool:
    """Whether the operator turned direct writes on. Absent means off."""
    return os.getenv("PRELOOP_AGENT_DIRECT_WRITES", "").lower() in {
        "true",
        "1",
        "on",
        "yes",
    }


# Changes that would alter what the agent itself may do, need a credential or
# an outside sign-in, or start work with the person's authority elsewhere.
# The person makes these in the console.
_FORM_ONLY = tuple(
    "/api/v1/" + prefix
    for prefix in (
        "agent",
        "ai-models",
        "auth",
        "account",
        "billing",
        "chat",
        "desktop",
        "audio",
        "flow-conversations",
        "mcp-servers",
        "tool-sets",
        "tool-configurations",
        "tools",
        "upstream-connections",
        "event-webhooks",
        "webhooks",
        "signing",
        "telemetry",
        "runners",
        "runner-sessions",
        "ci-identities",
        "claude-org",
        "security-maintenance",
        "retention",
    )
)
# A hosted conversation started for a flow runs as the person.
_FORM_SUFFIXES = ("/conversations",)
# Anything that issues, rotates or delivers a secret, or leaves the account,
# and anything that decides or governs what a call may do: rules, approval
# routes and decisions also bind the agent's own calls.
_FORM_WORDS = re.compile(
    r"secret|token|credential|password|api-key|webhook|export|oauth|sso|mfa"
    r"|polic|approval|decision"
)
# A POST below an object has no before and after to draw. Only these become
# a card: the name of each states its whole effect, and none starts a run,
# steers one or decides anything. Every other such POST goes to the form.
_ACTIONS = frozenset(
    CORE_ROUTES["POST", "/api/v1/" + path][0]
    for path in (
        "access-requests/{request_id}/withdraw",
        "flows/{flow_id}/dismiss-preset-update",
        "flows/{flow_id}/restore",
        "invitations/{invitation_id}/resend",
        "issues/{issue_id}/comments",
        "operator-notes/{note_id}/cancel",
        "projects/{project_id}/refresh",
        "teams/{team_id}/members",
        "trackers/{tracker_id}/sync",
        "users/{user_id}/sessions/revoke-all",
    )
)

# Letters of any script count, so an address spelled with look-alike letters
# is still seen as an address. It is then never taken as typed.
_EMAIL = re.compile(r"[^\s@<>,;:\"'()\[\]]{1,64}@[\w-]+(?:\.[\w-]+)+")
_ADDRESS = re.compile(
    r"(?i)\b[a-z][a-z0-9+.-]*://[^\s\"'<>)\]]+"
    r"|\b(?:[^\W_](?:[\w-]*[^\W_])?\.)+[^\W\d_]{2,}(?::\d+)?(?:/[^\s\"'<>)\]]*)?"
    r"|\b\d{1,3}(?:\.\d{1,3}){3}(?::\d+)?\b"
    r"|\blocalhost(?::\d+)?\b"
)
# Full stops that a resolver reads as the dot of a host name.
_DOTS = str.maketrans("\u3002\uff0e\uff61", "...")
# Text the person carried in rather than typed: a code fence, a quoted line,
# a triple quote, or a long quoted span.
_PASTED = re.compile(
    r"```.*?(?:```|\Z)|\"\"\".*?(?:\"\"\"|\Z)|'''.*?(?:'''|\Z)"
    r"|^[ \t]*>[^\n]*"
    r"|\"[^\"\n]{120,}\"|“[^”]{120,}”",
    re.S | re.M,
)
_NUMBER = re.compile(r"\d+(?:[.,]\d+)*")
_UUID = re.compile(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")
_PEOPLE = frozenset(
    "user users username usernames member members person people assignee "
    "assignees approver approvers reviewer reviewers team teams group groups "
    "role roles recipient recipients invitee invitees grantee grantees "
    "email emails".split()
)
_MONEY = frozenset(
    "budget budgets amount amounts limit limits cap caps usd price prices "
    "pricing cost costs quota quotas threshold thresholds spend credit "
    "credits allowance max maximum min minimum rate cents dollars".split()
)
_CREDENTIAL = frozenset(
    "connection connections installation installations certificate vault "
    "keypair provider_account".split()
)


def _tokens(key: str) -> set[str]:
    """Split one field name into its lower-case words."""
    name = re.sub(r"(?<=[a-z])(?=[A-Z])", "_", key).lower().replace("-", "_")
    return {part for part in name.split("_") if part}


def _leaves(value: Any) -> Iterator[Any]:
    """Visit every scalar below a value."""
    if isinstance(value, dict):
        for child in value.values():
            yield from _leaves(child)
    elif isinstance(value, list):
        for child in value:
            yield from _leaves(child)
    else:
        yield value


def _resolved(text: str) -> str:
    """Bring a value to the form a mail or web resolver would act on.

    Wide and other compatibility letters become the plain ones, look-alike
    full stops become a dot and invisible format characters are dropped, so
    an address cannot hide from the patterns behind any of them.
    """
    plain = unicodedata.normalize("NFKC", text).translate(_DOTS)
    return "".join(ch for ch in plain if unicodedata.category(ch) != "Cf")


class Typed:
    """The person's own words in one conversation, for literal matching."""

    def __init__(self, messages: tuple[str, ...]) -> None:
        """Keep the typed text in lower case, and the numbers it contains.

        Quoted and code blocks are left out: the person carried that text
        in, and a value inside it was not typed. Case is lowered and nothing
        else is folded, so two different addresses never compare equal.

        Args:
            messages: Every message the person sent in this conversation.
        """
        self.text = "\n".join(_PASTED.sub(" ", m) for m in messages).lower()
        self.numbers: set[Decimal] = set()
        for match in _NUMBER.finditer(self.text):
            try:
                self.numbers.add(Decimal(match[0].replace(",", "")))
            except InvalidOperation:
                continue

    def has(self, value: str) -> bool:
        """Whether the person typed this exact value as a whole word.

        A value that is only the beginning or the end of a longer address
        the person typed does not count.
        """
        needle = value.strip().lower()
        if not needle:
            return False
        pattern = r"(?<![\w@.-])" + re.escape(needle) + r"(?![\w@-]|\.\w)"
        return re.search(pattern, self.text) is not None

    def number(self, value: Any) -> bool:
        """Whether the person typed this amount."""
        try:
            return Decimal(str(value).replace(",", "")) in self.numbers
        except (InvalidOperation, TypeError):
            return False


def _amount(text: str) -> bool:
    """Whether a string under a money field states an amount in any spelling."""
    if any(ch.isdigit() for ch in text):
        return True
    try:
        Decimal(text.strip())
    except InvalidOperation:
        return False
    return True


def _names(db: Session, account_id: UUID, tokens: set[str], value: str) -> list[str]:
    """Resolve an identity reference to the names a person would type."""
    names: list[str] = []
    if _UUID.fullmatch(value) is None:
        return [value]
    if tokens & {"team", "teams", "group", "groups"}:
        team = crud_team.get(db, value, account_id=str(account_id))
        if team:
            names.append(team.name)
    if tokens & {"role", "roles"}:
        role = crud_role.get(db, value)
        if role and role.account_id in (None, account_id):
            names.append(role.name)
    if not names:
        user = crud_user.get(db, id=value, account_id=str(account_id))
        if user:
            names.extend(
                str(name)
                for name in (user.email, user.username, user.full_name)
                if name
            )
    return names


def withheld(
    db: Session, account_id: UUID, arguments: dict[str, Any], typed: Typed
) -> tuple[str, ...]:
    """Name the kinds of value in a request that the person did not type.

    Email addresses, people, teams and roles, web addresses and hosts, money
    amounts and limits, and credential references give access or send things
    out. Each must appear literally in the person's own messages.

    Args:
        db: Session used to resolve people, teams and roles by id.
        account_id: The account every reference is resolved in.
        arguments: The validated path, query and body of the request.
        typed: The person's messages in this conversation.

    Returns:
        Server-worded kinds, empty when every such value was typed.
    """
    missing: list[str] = []

    def note(kind: str) -> None:
        if kind not in missing:
            missing.append(kind)

    def addresses(raw: str) -> None:
        """Find every address in a string. One outside plain ASCII is never typed."""
        text = _resolved(raw)
        for match in _EMAIL.finditer(text):
            if not match[0].isascii() or not typed.has(match[0]):
                note(EMAIL_KIND)
        for match in _ADDRESS.finditer(_EMAIL.sub(" ", text)):
            found = match[0].rstrip(".,;")
            if not found.isascii() or not typed.has(found):
                note(ADDRESS_KIND)

    def visit(value: Any, tokens: set[str]) -> None:
        if isinstance(value, dict):
            for key, child in value.items():
                # A map may be keyed by the address it grants something to.
                addresses(str(key))
                visit(child, tokens | _tokens(str(key)))
            return
        if isinstance(value, list):
            for child in value:
                visit(child, tokens)
            return
        if value is None or isinstance(value, bool):
            return
        text = str(value)
        if isinstance(value, str):
            addresses(text)
        if tokens & _CREDENTIAL and not typed.has(text):
            note(CREDENTIAL_KIND)
        if tokens & _PEOPLE:
            if isinstance(value, str):
                names = _names(db, account_id, tokens, text)
                if not any(typed.has(name) for name in names):
                    note(PEOPLE_KIND)
            elif not typed.number(value):
                note(PEOPLE_KIND)
        if tokens & _MONEY:
            if not isinstance(value, str):
                stated = typed.number(value)
            elif _amount(text):
                # "1e6", "+500" and "$500" are amounts too.
                stated = typed.number(text.strip()) or typed.has(text)
            else:
                stated = True
            if not stated:
                note(MONEY_KIND)

    for part in ("path", "query", "body"):
        visit(arguments.get(part) or {}, set())
    return tuple(missing)


def _for_the_form(op: Operation) -> bool:
    """Whether a write is never drawn as a card, whatever its arguments.

    A delete removes what hangs below the object too, and a plain before
    and after cannot list that, so every delete is made in the console.
    """
    return bool(
        op.template.startswith(_FORM_ONLY)
        or op.template.endswith(_FORM_SUFFIXES)
        or _FORM_WORDS.search(op.template)
        or op.method == "DELETE"
        or (op.method == "POST" and op.operation_id not in _ACTIONS)
    )


def card_read(manifest: Manifest, op: Operation) -> Operation | None:
    """The read a plain before and after is drawn from, if ``op`` may have one.

    Returns:
        The reviewed read of the object, or None when the change goes to the
        console form instead.
    """
    return None if _for_the_form(op) else _read_for(manifest, op)


def _read_for(manifest: Manifest, op: Operation) -> Operation | None:
    """Find the reviewed read of the object a write changes, if there is one.

    An update or delete reads its own path. An action below an object reads
    the object. Creating something new has nothing to read first.
    """
    by_route = {
        (item.method, item.template): item for item in manifest.operations.values()
    }
    template = op.template
    if op.method in {"PUT", "PATCH", "DELETE"}:
        if not template.endswith("}"):
            return None
    elif op.method == "POST":
        parts = template.split("/")
        while parts and not parts[-1].startswith("{"):
            parts.pop()
        if "/".join(parts) == template or not parts:
            return None
        template = "/".join(parts)
    else:
        return None
    read = by_route.get(("GET", template))
    if (
        read is None
        or not read.reviewed
        or read.kind != Kind.READ
        or read.read_kind not in {ReadKind.PLAIN, ReadKind.CONTENT}
        or read.operation_id in agent_reads.OWN_ONLY
        or read.operation_id in agent_reads.ROW_ONLY
    ):
        return None
    return read


_NAME_FIELDS = ("name", "title", "display_name", "full_name", "key", "slug")
_VERSION_FIELDS = ("revision", "config_revision", "version", "updated_at")


@dataclass(frozen=True)
class Context:
    """What the host knows about one admitted turn. Supplied to the broker.

    ``plan`` is the only way a write outside the turn's grant can be
    previewed. Everything it returns waits for the person's confirmation.
    """

    account_id: UUID
    owner_id: UUID
    conversation_id: UUID
    turn: int
    revision: str
    held: frozenset[str]
    direct: bool
    typed: tuple[str, ...]
    release: bool = False

    def live(self, db: Session) -> bool:
        """Recheck the owner, the turn and the policy under the commit lock.

        A person can still confirm an open card after the day's money amount
        is used up, because confirming makes no model call. An emergency
        stop, lost access or a switched-off agent still refuses.
        """
        from preloop.services import builtin_conversation as agent

        user = crud_user.get(db, id=self.owner_id)
        thread = flow_conversation.get(
            db, self.conversation_id, self.account_id, lock=True
        )
        if (
            not user
            or not thread
            or thread.turns != self.turn
            or thread.end_requested
            or thread.state in {"ended", "failed"}
        ):
            return False
        current = agent.eligibility(db, user)
        usable = current["available"] or (
            self.release and current["reason"] == "daily_cap"
        )
        return bool(usable and current["revision"] == self.revision)

    def curated(
        self, entry: dict[str, Any], *, proposer: str, batch: bool = False
    ) -> tuple[frozenset[str], dict[str, WritePlan]]:
        """Build the locking plan of one curated action on one resolved target.

        Args:
            entry: Action id, target, name, version and exact arguments, as
                resolved by the server from the person's words or a request.
            proposer: ``person`` when the person named this change.
            batch: Part of a reviewed plan, whose review is the consent.

        Returns:
            The operations the plan needs, and the plan keyed by its exact
            arguments. Both are empty for an action without a builder.
        """
        from preloop.services.management_tools import intent_key

        action = next(
            (a for a in definitions().actions if a.id == entry.get("action")), None
        )
        if not action or action.id not in BUILDERS or not action.operation_id:
            return frozenset(), {}
        invite = action.id == "person.invite"
        retire = action.id == "flow.retire"
        read = INVITATIONS if invite else FLOW
        args, target = entry["arguments"], entry["target"]
        held = action.id in self.held
        if batch:
            consent = held
        else:
            # Without a card only when every condition of the direct lane holds.
            consent = not (
                self.direct
                and proposer == PERSON
                and action.id in DIRECT
                and bool(action.undo)
                and not held
            )
        revision = self.revision

        def project(current: Any) -> Projection:
            """Bind the preview to the resolved target and its exact version."""
            if invite:
                if (
                    not isinstance(current, dict)
                    or not isinstance(current.get("invitations"), list)
                    or any(
                        item.get("email") == target for item in current["invitations"]
                    )
                ):
                    raise ToolError(
                        "Check existing invitations before inviting this person."
                    )
                change = Change(
                    target, "Invite " + target, "absent", None, args["body"]
                )
            else:
                if (
                    not isinstance(current, dict)
                    or current.get("id") != target
                    or current.get("revision") != entry["version"]
                    or current.get("name") != entry["name"]
                ):
                    raise ToolError("The flow changed. Choose it again.")
                change = Change(
                    target,
                    entry["name"],
                    str(entry["version"]),
                    {
                        "is_enabled": current["is_enabled"],
                        **({"retired": False} if retire else {}),
                    },
                    {"is_enabled": False, "retired": True} if retire else args["body"],
                )
            return Projection(
                (change,),
                (Effect(frozenset({target}), revision, revision),),
                requires_consent=consent,
            )

        def verify(db: Session, changes: tuple[Change, ...]) -> bool:
            """Keep the policy, the turn and the object locked until commit."""
            if not self.live(db):
                return False
            if invite:
                # The invitation handler serializes seats and rechecks duplicates.
                return True
            flow = crud_flow.get(
                db, id=target, account_id=self.account_id, for_update=True
            )
            return bool(
                flow
                and flow.config_revision == entry["version"]
                and flow.retired_at is None
                and (retire or flow.is_enabled != args["body"]["is_enabled"])
                and flow.name == entry["name"]
            )

        plan = WritePlan(read, args.get("path", {}), {}, project, verify)
        return frozenset({read, action.operation_id}), {
            intent_key(action.operation_id, args): plan
        }

    def _flow_entry(
        self, db: Session, action: str, arguments: dict[str, Any]
    ) -> dict[str, Any]:
        """Resolve a flow change by id to the entry its builder needs."""
        user = crud_user.get(db, id=self.owner_id)
        flow = crud_flow.get(
            db,
            id=str((arguments.get("path") or {}).get("flow_id", "")),
            account_id=self.account_id,
        )
        if (
            not user
            or not flow
            or flow.retired_at is not None
            or not filter_viewable(db, user, VISIBLE_FLOW, [flow])
        ):
            raise ToolError("Cannot read the target. Use the console.")
        return {
            "action": action,
            "target": str(flow.id),
            "name": flow.name,
            "version": flow.config_revision,
            "arguments": arguments,
        }

    def _curated_request(
        self, db: Session, op: Operation, arguments: dict[str, Any], typed: Typed
    ) -> dict[str, Any] | None:
        """Match a request to a curated builder by its exact shape."""
        body = arguments.get("body")
        extra = set(arguments) - {"path", "body"}
        if op.operation_id == UPDATE_FLOW and not extra:
            if body == {"is_enabled": False}:
                return self._flow_entry(db, "flow.pause", arguments)
            if body == {"is_enabled": True}:
                return self._flow_entry(db, "flow.resume", arguments)
        if (
            op.operation_id == RETIRE_FLOW
            and not extra
            and isinstance(body, dict)
            and set(body) == {"config_revision"}
        ):
            entry = self._flow_entry(db, "flow.retire", arguments)
            if entry["version"] != body["config_revision"]:
                raise ToolError("The flow changed. Choose it again.")
            return entry
        if op.operation_id == INVITE:
            if set(arguments) != {"body"} or not isinstance(body, dict):
                raise FormRequiredError()
            if set(body) != {"email"} or not isinstance(body["email"], str):
                raise FormRequiredError(withheld=(PEOPLE_KIND,))
            try:
                address = InvitationCreate(email=body["email"]).email
            except ValidationError:
                raise ToolError("Invalid management arguments.") from None
            if (
                address != body["email"]
                or not address.isascii()
                or not typed.has(address)
            ):
                raise FormRequiredError(withheld=(EMAIL_KIND,))
            return {
                "action": "person.invite",
                "target": address,
                "arguments": arguments,
            }
        return None

    def _commented_issue(
        self, db: Session, arguments: dict[str, Any]
    ) -> Callable[[dict[str, Any]], bool]:
        """Tell whether a read issue is the one a comment would be posted to.

        The comment is sent to the tracker of one project, under the number
        the request names. The same number exists in other projects, so the
        project is resolved here exactly as the comment's handler resolves
        it, and the issue on the card must belong to it under that number.

        Raises:
            ToolError: The organization or project cannot be resolved.
        """
        from fastapi import HTTPException

        from preloop.api.common import resolve_tracker_project

        query = arguments.get("query") or {}
        number = str((arguments.get("path") or {}).get("issue_id", ""))
        try:
            _, project = resolve_tracker_project(
                str(query.get("organization", "")),
                str(query.get("project", "")),
                db,
                self.account_id,
            )
        except HTTPException:
            raise ToolError("Cannot read the target. Use the console.") from None
        project_id = str(project.id)

        def same(current: dict[str, Any]) -> bool:
            return str(current.get("project_id")) == project_id and number in {
                str(current.get("external_id")),
                str(current.get("key")),
            }

        return same

    def plan(
        self,
        db: Session,
        manifest: Manifest,
        op: Operation,
        arguments: dict[str, Any],
    ) -> WritePlan:
        """Preview a write the person did not ask for in those words.

        Args:
            db: Session for resolving names. Nothing is written.
            manifest: The broker's reviewed operations.
            op: The reviewed, non-person-only write.
            arguments: Its validated path, query and body.

        Returns:
            A plan that always waits for the person's confirmation.

        Raises:
            FormRequiredError: The person must use the console form: a value
                they did not type, a change to the agent's own means, or an
                object the server cannot read first.
            ToolError: The target cannot be read or changed since.
        """
        from preloop.services.management_tools import intent_key

        if op.kind not in {Kind.WRITE, Kind.PROTECTED} or not op.reviewed:
            raise FormRequiredError("Only a person can do this in the console.")
        typed = Typed(self.typed)
        entry = self._curated_request(db, op, arguments, typed)
        if entry is not None:
            _, plans = self.curated(entry, proposer=AGENT)
            return plans[intent_key(op.operation_id, arguments)]
        if _for_the_form(op):
            raise FormRequiredError()
        missing = withheld(db, self.account_id, arguments, typed)
        if missing:
            raise FormRequiredError(withheld=missing)
        body = arguments.get("body")
        if op.operation_id == UPDATE_FLOW and (
            not isinstance(body, dict) or set(body) - FLOW_CARD_FIELDS
        ):
            raise FormRequiredError()
        read = card_read(manifest, op)
        if read is None:
            raise FormRequiredError()
        path = arguments.get("path") or {}
        names = re.findall(r"{([^}]+)}", read.template)
        if any(name not in path for name in names):
            raise ToolError("Invalid management arguments.")
        read_path = {name: path[name] for name in names}
        target = str(read_path[names[-1]])
        # The card is drawn from this read, so the read must be told
        # everything that selects the object. A selector the read does not
        # take, in the query or in the body, could send the change to
        # another object than the one shown.
        selectors = {
            str(parameter.get("name"))
            for parameter in getattr(read, "parameters", None) or ()
            if parameter.get("in") == "query"
        }
        query = arguments.get("query") or {}
        if set(query) - selectors or (isinstance(body, dict) and selectors & set(body)):
            raise FormRequiredError()
        if op.operation_id == COMMENT:
            same = self._commented_issue(db, arguments)
        else:
            key = names[-1]

            def same(current: dict[str, Any]) -> bool:
                """The read returned the object the path names by its own id."""
                return target in {str(current.get("id")), str(current.get(key))}

        return WritePlan(
            read.operation_id,
            read_path,
            dict(query),
            _generic(op, arguments, target, same),
            lambda db, changes: self.live(db),
            # Nothing is known about this handler's transaction, so the
            # request is consumed before it runs and can never run twice.
            atomic=False,
        )


def _dotted(value: Any) -> bool:
    """Whether any field name at any depth contains a dot."""
    if isinstance(value, dict):
        return any("." in str(key) or _dotted(child) for key, child in value.items())
    if isinstance(value, list):
        return any(_dotted(child) for child in value)
    return False


def _generic(
    op: Operation,
    arguments: dict[str, Any],
    target: str,
    same: Callable[[dict[str, Any]], bool],
) -> Callable[[Any], Projection]:
    """Draw a plain before and after from the object's own read.

    Args:
        op: The write.
        arguments: Its validated path, query and body.
        target: The id the write's path names.
        same: Whether the object that was read is the one the write changes.

    Raises:
        FormRequiredError: The request cannot be shown field by field
            without one field standing in for another, or the object read
            is not provably the one the write would change.
    """
    body = arguments.get("body")
    query = arguments.get("query") or {}
    # The card names nested fields with dots. A field whose own name has a
    # dot could be drawn over another, so the card would not show the request.
    if _dotted(body) or _dotted(query):
        raise FormRequiredError()

    def project(current: Any) -> Projection:
        """Show exactly the request beside the fields it replaces."""
        if not isinstance(current, dict) or not same(current):
            # A number or a name can resolve to one object when read and to
            # another when written. The card would show the wrong one.
            raise FormRequiredError()
        name = next(
            (
                str(current[field])
                for field in _NAME_FIELDS
                if isinstance(current.get(field), str) and current[field].strip()
            ),
            target,
        )[:200]
        version = next(
            (
                str(current[field])
                for field in _VERSION_FIELDS
                if current.get(field) is not None
            ),
            digest(current)[:16],
        )
        before: dict[str, Any]
        after: dict[str, Any]
        if op.method in {"PUT", "PATCH"}:
            if not isinstance(body, dict) or not body:
                raise FormRequiredError()
            before = {key: current[key] for key in body if key in current}
            after = dict(body)
        elif op.method == "DELETE":
            before, after = {"exists": True}, {"exists": False}
        else:
            step = ".".join(
                part
                for part in op.template.rsplit("}", 1)[-1].split("/")
                if part and not part.startswith("{")
            )
            before = {}
            after = {step or "request": body if body not in (None, {}) else "requested"}
        if query:
            if "query" in after:
                # A body field of that name would be hidden behind this one.
                raise FormRequiredError()
            after = {**after, "query": query}
        change = Change(target, name, version, before, after)
        return Projection(
            (change,),
            (Effect(frozenset({target}), "unchanged", "unchanged", op.kind),),
            requires_consent=True,
        )

    return project

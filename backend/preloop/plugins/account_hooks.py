"""Extension seams for account hierarchy and multi-account membership.

Account hierarchy (subaccounts, grants, sharing, access rules, pooled
billing) is implemented by an extension. A few of its decisions sit on open
source request paths: sign in, "sign out everywhere",
gateway model resolution, tool policy, runner dispatch, budgets, the kill
switch, the trial gate and usage summaries. Each of those paths consults one
of the registries below.

Every registry holds ``None`` until a plugin registers something, normally
from :meth:`preloop.plugins.base.Plugin.on_startup` (and from
``on_gateway_startup`` for the hooks a gateway-only process consults: H3 to
H7). Registries are read on every call, never captured at import or
decoration time, because plugins start after the routes exist. Call sites test for
``None`` before doing anything, so with nothing registered they behave
exactly as before and issue no extra query. H10 is the exception:
``GET /users/me`` always resolves a runner policy, and with no provider it
reads the account through the CRUD layer. The last registration wins;
registering ``None`` clears a hook.

Isolation is kept by construction: every query still filters on one
``account_id``. Resources owned by another account enter only through the
visibility provider (H3), at the named resolution points, and credentials of
such a resource are resolved on the server from its owner and never
serialized to the caller.

Hooks run inside the caller's transaction and must not commit. They run on
request paths, so they should answer from an index or a per-account cache.

Hooks:

* H1 :class:`LoginRowSelector`: which eligible membership a password sign-in
  lands on. Verification/recovery proofs name their canonical Person directly.
* H2 :data:`RevokeFanout`: other user rows whose sessions a revoke also ends.
* H3 :class:`VisibilityProvider`: ids owned by another account but visible
  in this one.
* H4 :data:`Authorizer`: one ``authorize(ctx, action, resource)`` decision.
* H5 :class:`BudgetExtension`: extra budget policies to enforce and extra
  spend buckets to increment.
* H6 :class:`HaltAncestry`: halted scopes an account inherits.
* H7 :data:`BillingAccountResolver`: whose subscription applies.
* H8 needs no registry: usage summary crud takes an optional
  ``account_ids`` list.
* H9 :class:`SessionHook`: what signing out of a console session does
  beyond clearing it, and extra revocation of individual JWTs.
* H10 :data:`RunnerPolicyProvider`: the ``runner_policy`` object on
  ``GET /users/me``. With nothing registered, the OSS default is served.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import (
    TYPE_CHECKING,
    Any,
    Callable,
    Collection,
    Iterable,
    Literal,
    Mapping,
    Optional,
    Sequence,
)

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from preloop.models.models import AIModel, BudgetPolicy, User

logger = logging.getLogger(__name__)

# Optional factor management and step-up policy. The provider is consulted at
# call time; OSS installs have no organization-wide enforcement.
FactorRemovalPolicy = Callable[["Session", "User", str], None]
StepUpPolicy = Callable[["Session", "User", str], Optional[int]]
_factor_removal_policy: Optional[FactorRemovalPolicy] = None
_step_up_policy: Optional[StepUpPolicy] = None
SignInStrengthPolicy = Callable[["Session", "User", dict[str, Any], str], None]
_sign_in_strength_policy: Optional[SignInStrengthPolicy] = None


def register_sign_in_strength_policy(provider: Optional[SignInStrengthPolicy]) -> None:
    """Register a membership policy that may restrict a human session to enrollment."""
    global _sign_in_strength_policy
    _sign_in_strength_policy = provider


def apply_sign_in_strength_policy(
    db: "Session", user: "User", claims: dict[str, Any], purpose: str
) -> None:
    """Re-evaluate enrollment on every session boundary; absent policy is inert."""
    claims.pop("enroll_only", None)
    if _sign_in_strength_policy is not None:
        _sign_in_strength_policy(db, user, claims, purpose)


def register_factor_removal_policy(provider: Optional[FactorRemovalPolicy]) -> None:
    """Register a guard that may refuse removal of a user's strong factor."""
    global _factor_removal_policy
    _factor_removal_policy = provider


def get_factor_removal_policy() -> Optional[FactorRemovalPolicy]:
    """Return the optional edition guard, or no policy in OSS."""
    return _factor_removal_policy


def register_step_up_policy(provider: Optional[StepUpPolicy]) -> None:
    """Register an action-to-freshness-window policy; None clears the hook."""
    global _step_up_policy
    _step_up_policy = provider


def enforce_step_up_policy(
    db: "Session", user: "User", request: Any, action: str
) -> None:
    """Consult an edition's policy only for user sessions on named actions.

    With no provider this does no work. API keys and channel credentials do
    not gain a new dependency on a console session.
    """
    if _step_up_policy is None or getattr(user, "_auth_api_key", None) is not None:
        return
    if getattr(getattr(request, "state", None), "paired_channel_action", False) is True:
        return
    from preloop.services.authentication_policy import (
        check_recent_strong_auth,
        request_authentication_context,
    )

    window = _step_up_policy(db, user, action)
    if window is not None and window > 0:
        check_recent_strong_auth(
            db, user, request_authentication_context(request, user), window
        )


# ---------------------------------------------------------------------------
# H1: login row selector
# ---------------------------------------------------------------------------

#: What the selected row is for. ``login`` covers ``/token`` and
#: ``/token/json``; ``verify_email`` and ``reset_password`` cover the
#: token-bound links; ``resend_verification`` and ``forgot_password`` cover
#: the address-based requests that mail those links.
LoginPurpose = Literal[
    "login",
    "verify_email",
    "reset_password",
    "resend_verification",
    "forgot_password",
]


class LoginRowSelector:
    """Choose the user row a sign in, verification or reset acts on.

    The default keeps today's behaviour: a sign in lands on the row whose
    credentials were checked, a link acts on the row it names, and an
    address-based request acts on every row that holds the address. An
    extension that models one person with a row per membership overrides
    these to land in the last active membership, or the only one.
    """

    def select_row(
        self, db: "Session", *, user: "User", purpose: LoginPurpose
    ) -> "User":
        """Return the row to act on, given the row that was authenticated.

        Args:
            db: Database session of the request.
            user: Row whose credentials or link were verified.
            purpose: ``login`` on built-in authentication paths.

        Returns:
            The eligible membership the session is minted for. It must share
            the authenticated Person; core validates identity and account gates.
        """
        return user


_login_row_selector: Optional[LoginRowSelector] = None


def register_login_row_selector(selector: Optional[LoginRowSelector]) -> None:
    """Register (or clear, with ``None``) the H1 login row selector."""
    global _login_row_selector
    _login_row_selector = selector


def get_login_row_selector() -> Optional[LoginRowSelector]:
    """Return the registered H1 selector, or ``None``."""
    return _login_row_selector


def select_login_row(db: "Session", user: "User", *, purpose: LoginPurpose) -> "User":
    """Apply H1 to an authenticated row; the row itself when unset."""
    selector = _login_row_selector
    if selector is None:
        return user
    return selector.select_row(db, user=user, purpose=purpose)


# ---------------------------------------------------------------------------
# H2: revoke fan-out
# ---------------------------------------------------------------------------

#: ``(db, user_id) -> user ids``. Given a row whose ``auth_generation`` is
#: being bumped, return the other rows to bump in the same transaction (for
#: example every membership row of the same person). The row itself may be
#: included; it is bumped once.
RevokeFanout = Callable[["Session", Any], Iterable[Any]]

_revoke_fanout: Optional[RevokeFanout] = None


def register_revoke_fanout(fanout: Optional[RevokeFanout]) -> None:
    """Register (or clear, with ``None``) the H2 revoke fan-out."""
    global _revoke_fanout
    _revoke_fanout = fanout


def get_revoke_fanout() -> Optional[RevokeFanout]:
    """Return the registered H2 fan-out, or ``None``."""
    return _revoke_fanout


# ---------------------------------------------------------------------------
# H3: visibility provider
# ---------------------------------------------------------------------------

#: Resource types the visibility provider is asked about.
VISIBLE_AI_MODEL = "ai_model"
VISIBLE_MCP_SERVER = "mcp_server"
VISIBLE_MANAGED_AGENT = "managed_agent"
VISIBLE_FLOW = "flow"
VISIBLE_RUNNER = "runner"


class VisibilityProvider:
    """Ids of rows owned by another account that are visible in this one.

    Consulted only at named resolution points: gateway model resolution
    (``ai_model``), MCP server and tool resolution (``mcp_server``; tools
    follow their server), and the managed agent, flow and runner list and
    dispatch queries. The caller still filters its own rows on
    ``account_id`` and adds these ids with an ``OR``; an own row always comes
    first so an own alias shadows a shared one.
    """

    def extra_visible_ids(
        self, db: "Session", account_id: Any, resource_type: str
    ) -> Collection[Any]:
        """Return ids of ``resource_type`` rows visible in ``account_id``.

        Args:
            db: Database session of the request.
            account_id: Account the request runs in.
            resource_type: One of the ``VISIBLE_*`` constants.

        Returns:
            Ids owned elsewhere (empty by default).
        """
        return ()


_visibility_provider: Optional[VisibilityProvider] = None


def register_visibility_provider(provider: Optional[VisibilityProvider]) -> None:
    """Register (or clear, with ``None``) the H3 visibility provider."""
    global _visibility_provider
    _visibility_provider = provider


def get_visibility_provider() -> Optional[VisibilityProvider]:
    """Return the registered H3 provider, or ``None``."""
    return _visibility_provider


def extra_visible_ids(db: "Session", account_id: Any, resource_type: str) -> list[Any]:
    """Ids of ``resource_type`` owned elsewhere but visible in ``account_id``.

    Returns an empty list without calling anything when no provider is
    registered. Callers use the empty result to keep their original query.
    """
    provider = _visibility_provider
    if provider is None or account_id is None:
        return []
    return list(provider.extra_visible_ids(db, account_id, resource_type) or ())


# ---------------------------------------------------------------------------
# H4: authorize
# ---------------------------------------------------------------------------

#: Actions passed to :func:`authorize` by the open source call sites. The
#: ``require_permission`` decorator passes the permission name itself (for
#: example ``view_flows``) with no resource.
ACTION_MODEL_INVOKE = "model:invoke"
ACTION_TOOL_CALL = "tool:call"
ACTION_RUNNER_ACCEPT = "runner:accept"
ACTION_FLOW_RUN = "flow:run"
ACTION_RESOURCE_SHARE = "resource:share"
ACTION_RESOURCE_VIEW = "resource:view"
#: Start (or steer) a remote harness session on a personal runner (#1483).
#: The open source rule is "runner owner or account admin", see
#: :func:`may_start_runner_session`.
ACTION_RUNNER_SESSION_START = "runner:session_start"


@dataclass(frozen=True)
class Decision:
    """Outcome of one :func:`authorize` call.

    Attributes:
        effect: ``allow`` or ``deny``. Deny wins over every other control;
            allow never widens what the existing controls allow.
        rule_ids: Rules that decided, for audit and explain output.
        reason: Human-readable reason, shown on a denial.
    """

    effect: Literal["allow", "deny"]
    rule_ids: tuple[str, ...] = ()
    reason: Optional[str] = None

    @property
    def allowed(self) -> bool:
        """Whether the decision lets the action proceed."""
        return self.effect != "deny"


ALLOW = Decision("allow")


@dataclass(frozen=True)
class AuthorizationContext:
    """Who is asking, in which account.

    Attributes:
        account_id: Account the request runs in.
        db: Session of the request (sync or async, as the call site has).
        user: Authenticated user row, when there is one.
        principal: The call site's principal object when it has more than a
            user (gateway auth context, runner, flow execution).
        attributes: Call-site attributes (tool name, pool, subject ids).
    """

    account_id: Any
    db: Any = None
    user: Any = None
    principal: Any = None
    attributes: Mapping[str, Any] = field(default_factory=dict)


#: ``(ctx, action, resource) -> Decision``.
Authorizer = Callable[[AuthorizationContext, str, Any], Decision]

_authorizer: Optional[Authorizer] = None


def register_authorizer(authorizer: Optional[Authorizer]) -> None:
    """Register (or clear, with ``None``) the H4 authorizer."""
    global _authorizer
    _authorizer = authorizer


def get_authorizer() -> Optional[Authorizer]:
    """Return the registered H4 authorizer, or ``None``."""
    return _authorizer


def authorize(ctx: AuthorizationContext, action: str, resource: Any = None) -> Decision:
    """Ask the registered authorizer; allow when none is registered."""
    authorizer = _authorizer
    if authorizer is None:
        return ALLOW
    if isinstance(resource, dict) and "owner_display_name" in resource:
        # People can edit this label, so a rule must not be able to match it.
        resource = {k: v for k, v in resource.items() if k != "owner_display_name"}
    decision = authorizer(ctx, action, resource)
    return decision if decision is not None else ALLOW


#: Route flow work to a runner the caller does not own (pin it in a flow,
#: count it in harness options, or lease a pinned run to it). Same widening
#: rule as :data:`ACTION_RUNNER_SESSION_START`; the EE runner sharing plugin
#: answers it for runners shared with the ``flows`` scope (EE #186).
ACTION_RUNNER_FLOW_USE = "runner:flow_use"


def runner_default_allowed(user: Any, runner: Any, *, is_account_admin: bool) -> bool:
    """The open source runner rule: its registrant or an account admin.

    Args:
        user: Acting user, or None.
        runner: The ``FlowRunner`` row.
        is_account_admin: Whether ``user`` administers the runner's account.

    Returns:
        True when the default rule lets ``user`` use ``runner``.
    """
    same_account = user is not None and str(runner.account_id) == str(
        getattr(user, "account_id", None)
    )
    is_owner = (
        same_account
        and runner.registered_by_user_id is not None
        and str(runner.registered_by_user_id) == str(user.id)
    )
    return bool(same_account and (is_owner or is_account_admin))


def _may_use_runner(
    ctx: AuthorizationContext, runner: Any, action: str, *, is_account_admin: bool
) -> Decision:
    user = ctx.user
    default_allowed = runner_default_allowed(
        user, runner, is_account_admin=is_account_admin
    )
    authorizer = _authorizer
    if authorizer is not None:
        attrs = dict(ctx.attributes)
        attrs["default_allowed"] = default_allowed
        decision = authorizer(
            AuthorizationContext(
                account_id=ctx.account_id,
                db=ctx.db,
                user=user,
                principal=ctx.principal,
                attributes=attrs,
            ),
            action,
            runner,
        )
        if decision is not None:
            if not decision.allowed:
                return Decision(
                    "deny",
                    decision.rule_ids,
                    decision.reason or "not_runner_owner",
                )
            if decision.rule_ids and not default_allowed:
                return decision
    if default_allowed:
        return ALLOW
    return Decision("deny", ("oss:runner_owner_or_admin",), "not_runner_owner")


def may_start_runner_session(
    ctx: AuthorizationContext, runner: Any, *, is_account_admin: bool
) -> Decision:
    """Decide :data:`ACTION_RUNNER_SESSION_START` for one runner.

    Default rule: the user who registered the runner, or an account admin,
    in the runner's own account. The registered authorizer is then asked
    with ``attributes["default_allowed"]`` set. It may always deny. It may
    widen the default (team sharing of a runner) only with an explicit
    ``allow`` that names the rules which granted it, so an authorizer that
    simply has no opinion never opens someone's laptop to other members.

    Call sites set ``attributes["operation"]`` (``options``, ``start``,
    ``list``, ``turn``, ``stop``, ``heartbeat``) and, when known,
    ``harness``, ``workspace_kind`` and ``workspace_id``.

    Args:
        ctx: Caller context; ``ctx.user`` is the acting user.
        runner: The ``FlowRunner`` row.
        is_account_admin: Whether the caller administers ``ctx.account_id``.

    Returns:
        The decision; a denial carries ``reason="not_runner_owner"`` unless
        the authorizer gave its own reason.
    """
    return _may_use_runner(
        ctx, runner, ACTION_RUNNER_SESSION_START, is_account_admin=is_account_admin
    )


def may_use_runner_for_flows(
    ctx: AuthorizationContext, runner: Any, *, is_account_admin: bool
) -> Decision:
    """Decide :data:`ACTION_RUNNER_FLOW_USE` for one runner.

    Same rule and widening contract as :func:`may_start_runner_session`.
    Call sites set ``attributes["operation"]`` (``pin``, ``options``) and,
    when known, ``harness`` and ``workspace_id``.
    """
    return _may_use_runner(
        ctx, runner, ACTION_RUNNER_FLOW_USE, is_account_admin=is_account_admin
    )


#: ``(db, user, runner) -> reason or None``. A reason waives the per-start
#: runner owner approval for a non-owner start; None keeps it (EE #186).
StartConsentWaiver = Callable[["Session", Any, Any], Optional[str]]

_start_consent_waiver: Optional[StartConsentWaiver] = None


def register_start_consent_waiver(waiver: Optional[StartConsentWaiver]) -> None:
    """Register (or clear, with ``None``) the per-start consent waiver."""
    global _start_consent_waiver
    _start_consent_waiver = waiver


def start_consent_waiver(db: "Session", user: Any, runner: Any) -> Optional[str]:
    """Why the runner owner's per-start approval is not needed, or None.

    With nothing registered the owner approves every non-owner start. The
    waiver never authorizes a start: it is asked only after the caller has
    passed :func:`may_start_runner_session` and every scope check.
    """
    waiver = _start_consent_waiver
    if waiver is None:
        return None
    return waiver(db, user, runner)


# Request-aware policy is separate from the legacy waiver for plugin compatibility.
RunnerStartConsent = Callable[["Session", Any, Any, Mapping[str, Any]], Optional[str]]
_runner_start_consent: Optional[RunnerStartConsent] = None


def register_runner_start_consent(provider: Optional[RunnerStartConsent]) -> None:
    """Register a request-scoped consent waiver; it never grants access."""
    global _runner_start_consent
    _runner_start_consent = provider


def runner_start_consent_waiver(
    db: "Session", user: Any, runner: Any, attributes: Mapping[str, Any]
) -> Optional[str]:
    """Ask a request-aware policy, falling back to the legacy admin waiver."""
    if _runner_start_consent is not None:
        return _runner_start_consent(db, user, runner, attributes)
    return start_consent_waiver(db, user, runner)


def filter_viewable(
    db: Any, user: Any, resource_type: str, resources: Sequence[Any]
) -> list[Any]:
    """Drop rows of a list endpoint the authorizer denies ``resource:view``.

    Used by the list endpoints of shareable kinds (models, MCP servers,
    managed agents, flows, runners). ``resource_type`` is one of the
    ``VISIBLE_*`` constants and is passed in ``ctx.attributes``. With no
    authorizer registered the rows come back unchanged, in order.
    """
    if resource_type == VISIBLE_MCP_SERVER:
        from preloop.services.runner_mcp import can_use

        resources = [row for row in resources if can_use(row, user)]
    if _authorizer is None:
        return list(resources)
    ctx = AuthorizationContext(
        account_id=getattr(user, "account_id", None),
        db=db,
        user=user,
        attributes={"resource_type": resource_type},
    )
    return [
        row for row in resources if authorize(ctx, ACTION_RESOURCE_VIEW, row).allowed
    ]


# ---------------------------------------------------------------------------
# H5: budget extension
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SpendScope:
    """One extra spend bucket to increment when spend is recorded.

    The bucket is expanded over every budget period and, when the request
    names a model alias, over the alias bucket and the all-models bucket,
    exactly like the account's own buckets.
    """

    account_id: Any
    subject_type: str
    subject_id: Any = None


class BudgetExtension:
    """Extra budget policies for a request, and extra buckets for its spend."""

    def extra_policies(
        self,
        db: "Session",
        *,
        account_id: Any,
        auth_context: Any,
        ai_model: AIModel,
        model_alias: Optional[str],
    ) -> Sequence[BudgetPolicy]:
        """Return policies to enforce on top of the account's own.

        A returned policy's spend is read from its own ``account_id`` (for
        example a parent's budget for this subaccount).
        """
        return ()

    def extra_spend_scopes(
        self,
        db: "Session",
        *,
        account_id: Any,
        subject_scopes: Sequence[tuple[str, Any]],
        model_alias: Optional[str],
    ) -> Sequence[SpendScope]:
        """Return extra buckets to increment in the same transaction.

        A scope may name another account (an ancestor) or the request's own
        account (a plugin subject such as ``team``). A scope equal to one of
        the request's own buckets is ignored, so it is never counted twice.
        """
        return ()


_budget_extension: Optional[BudgetExtension] = None


def register_budget_extension(extension: Optional[BudgetExtension]) -> None:
    """Register (or clear, with ``None``) the H5 budget extension."""
    global _budget_extension
    _budget_extension = extension


def get_budget_extension() -> Optional[BudgetExtension]:
    """Return the registered H5 extension, or ``None``."""
    return _budget_extension


# ---------------------------------------------------------------------------
# H6: halt ancestry
# ---------------------------------------------------------------------------


class HaltAncestry:
    """Halted scopes an account inherits (for example from an ancestor).

    The result is cached with the account's own scopes by the kill switch.
    When an inherited halt changes, the extension calls
    :func:`preloop.services.kill_switch.invalidate_kill_switch_cache_for_accounts`
    with every affected account.
    """

    def extra_halted_scopes(self, db: "Session", account_id: Any) -> Collection[str]:
        """Return scopes halted for ``account_id`` by another account."""
        return ()


_halt_ancestry: Optional[HaltAncestry] = None


def register_halt_ancestry(ancestry: Optional[HaltAncestry]) -> None:
    """Register (or clear, with ``None``) the H6 halt ancestry."""
    global _halt_ancestry
    _halt_ancestry = ancestry


def get_halt_ancestry() -> Optional[HaltAncestry]:
    """Return the registered H6 ancestry, or ``None``."""
    return _halt_ancestry


# ---------------------------------------------------------------------------
# H7: billing account resolver
# ---------------------------------------------------------------------------

#: ``(db, account_id) -> account_id`` whose subscription, plan and
#: entitlements apply to ``account_id``.
BillingAccountResolver = Callable[["Session", Any], Any]

_billing_account_resolver: Optional[BillingAccountResolver] = None


def register_billing_account_resolver(
    resolver: Optional[BillingAccountResolver],
) -> None:
    """Register (or clear, with ``None``) the H7 billing account resolver."""
    global _billing_account_resolver
    _billing_account_resolver = resolver


def get_billing_account_resolver() -> Optional[BillingAccountResolver]:
    """Return the registered H7 resolver, or ``None``."""
    return _billing_account_resolver


def billing_account_id(db: "Session", account_id: Any) -> Any:
    """Account whose subscription applies; ``account_id`` itself when unset."""
    resolver = _billing_account_resolver
    if resolver is None:
        return account_id
    resolved = resolver(db, account_id)
    return account_id if resolved is None else resolved


# ---------------------------------------------------------------------------
# H9: session hook
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class LogoutOutcome:
    """What the client does after a sign out, beyond clearing its tokens.

    Attributes:
        redirect_url: Same-origin path (``/...``) to navigate to instead of
            the client's default destination. Anything else is ignored by
            :func:`run_logout_hook`.
    """

    redirect_url: Optional[str] = None


def is_same_origin_path(url: Any) -> bool:
    """Whether ``url`` is a path on this origin (``/x``, not ``//x``)."""
    if not isinstance(url, str) or not url.startswith("/"):
        return False
    if url.startswith("//") or url.startswith("/\\"):
        return False
    return not any(ch in url for ch in ("\\", "\r", "\n", "\t"))


class SessionHook:
    """Extension points on the life of a console JWT session.

    The default keeps today's behaviour: sign out only clears the client, and
    no token is revoked beyond the generation and CLI session checks.
    """

    def on_logout(
        self, db: "Session", *, user: "User", claims: Mapping[str, Any]
    ) -> Optional[LogoutOutcome]:
        """Run when ``user`` signs out with a token carrying ``claims``.

        Runs inside the request transaction; the caller commits.

        Args:
            db: Database session of the request.
            user: The authenticated user of the token.
            claims: Every claim of the access token being signed out.

        Returns:
            An outcome for the client, or ``None`` for the default.
        """
        return None

    def is_token_revoked(
        self, db: "Session", *, user: "User", claims: Mapping[str, Any]
    ) -> bool:
        """Whether a signed, unexpired, current-generation JWT is revoked.

        Called on every JWT authentication while a hook is registered, so it
        must answer without a query for tokens it does not track.
        """
        return False


_session_hook: Optional[SessionHook] = None


def register_session_hook(hook: Optional[SessionHook]) -> None:
    """Register (or clear, with ``None``) the H9 session hook."""
    global _session_hook
    _session_hook = hook


def get_session_hook() -> Optional[SessionHook]:
    """Return the registered H9 hook, or ``None``."""
    return _session_hook


def run_logout_hook(
    db: "Session", user: "User", claims: Mapping[str, Any]
) -> LogoutOutcome:
    """Apply H9 on sign out; an empty outcome when unset.

    A redirect that is not a same-origin path is dropped, so a hook can never
    send the client to another site.
    """
    hook = _session_hook
    if hook is None:
        return LogoutOutcome()
    outcome = hook.on_logout(db, user=user, claims=claims)
    if outcome is None or not is_same_origin_path(outcome.redirect_url):
        return LogoutOutcome()
    return outcome


def is_token_revoked(db: "Session", user: "User", claims: Mapping[str, Any]) -> bool:
    """Apply H9 to an authenticated JWT; ``False`` when unset."""
    hook = _session_hook
    if hook is None:
        return False
    return bool(hook.is_token_revoked(db, user=user, claims=claims))


# ---------------------------------------------------------------------------
# H10: runner policy provider
# ---------------------------------------------------------------------------

#: ``(db, account_id, user) -> mapping | None``. ``None`` keeps the OSS
#: default. The mapping is the ``runner_policy`` object on ``GET /users/me``.
RunnerPolicyProvider = Callable[["Session", Any, "User"], Optional[Mapping[str, Any]]]

#: The same answers for many members of one account, by user id. A provider
#: that reads the database should offer it, so a roster is not one round trip
#: per member. A member missing from the answer counts as ``None``.
RunnerPolicyBatch = Callable[
    ["Session", Any, Sequence["User"]], Mapping[Any, Optional[Mapping[str, Any]]]
]

_runner_policy_provider: Optional[RunnerPolicyProvider] = None
_runner_policy_batch: Optional[RunnerPolicyBatch] = None


def register_runner_policy_provider(
    provider: Optional[RunnerPolicyProvider],
    *,
    batch: Optional[RunnerPolicyBatch] = None,
) -> None:
    """Register (or clear, with ``None``) the H10 runner policy provider.

    Args:
        provider: Answers for one member.
        batch: Answers for many members at once. Optional.
    """
    global _runner_policy_provider, _runner_policy_batch
    _runner_policy_provider = provider
    _runner_policy_batch = batch if provider is not None else None


def get_runner_policy_provider() -> Optional[RunnerPolicyProvider]:
    """Return the registered H10 provider, or ``None``."""
    return _runner_policy_provider


def provided_runner_policies(
    db: "Session", account_id: Any, users: Sequence["User"]
) -> list[Optional[Mapping[str, Any]]]:
    """Return what the H10 provider says about each user, in order.

    Args:
        db: Database session of the request.
        account_id: The account all users belong to.
        users: Members to ask about.

    Returns:
        One mapping or ``None`` per user. All ``None`` without a provider.
    """
    provider, batch = get_runner_policy_provider(), _runner_policy_batch
    if provider is None:
        return [None] * len(users)
    if batch is not None:
        known = batch(db, account_id, users)
        return [known.get(user.id) for user in users]
    return [provider(db, account_id, user) for user in users]


def oss_default_runner_policy(db: "Session", user: "User") -> dict[str, Any]:
    """Return the OSS runner policy for one user.

    ``requirement`` is ``optional``. ``can_decide`` is true for the account
    owner and for a single-user account, and false for every other member.
    Members still receive the prompt. A false ``can_decide`` only changes
    the decline copy the CLI prints.

    Args:
        db: Database session of the request.
        user: The authenticated user.

    Returns:
        The policy mapping served when no provider is registered, or when
        the provider returns ``None``.
    """
    from preloop.models.crud import crud_account, crud_user
    from preloop.schemas.auth import OSS_RUNNER_CAPABILITIES

    account = crud_account.get(db, id=user.account_id)
    is_owner = (
        account is not None
        and account.primary_user_id is not None
        and account.primary_user_id == user.id
    )
    member_count = crud_user.count_by_account(db, account_id=str(user.account_id))
    return {
        "requirement": "optional",
        "capabilities": list(OSS_RUNNER_CAPABILITIES),
        "mandated_capabilities": [],
        "grace_until": None,
        "can_decide": is_owner or member_count <= 1,
        "message": None,
    }


def resolve_runner_policy(db: "Session", user: "User") -> Mapping[str, Any]:
    """Return the runner policy for ``user``.

    A registered provider wins when it returns a mapping. ``None``, a
    missing provider, or a provider error falls back to the OSS default.
    The caller validates the mapping before putting it on the response.

    Args:
        db: Database session of the request.
        user: The authenticated user.

    Returns:
        A policy mapping. A provider mapping is not checked against the
        response schema here.
    """
    provider = _runner_policy_provider
    if provider is not None:
        try:
            provided = provider(db, user.account_id, user)
        except Exception:
            logger.error("runner policy provider failed; using the OSS default")
            provided = None
        if provided is not None:
            return dict(provided)
    return oss_default_runner_policy(db, user)


# ---------------------------------------------------------------------------


def reset_account_hooks() -> None:
    """Clear every registry (tests and plugin shutdown)."""
    register_login_row_selector(None)
    register_revoke_fanout(None)
    register_visibility_provider(None)
    register_authorizer(None)
    register_budget_extension(None)
    register_halt_ancestry(None)
    register_billing_account_resolver(None)
    register_session_hook(None)
    register_runner_policy_provider(None)
    register_sign_in_strength_policy(None)
    register_step_up_policy(None)
    register_factor_removal_policy(None)

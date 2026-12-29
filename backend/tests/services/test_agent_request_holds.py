"""One hold per model request of the Preloop agent, ended on every exit.

Real gateway routes, sessions and ledger run against a provider on this
machine. Nothing here reaches a real model.
"""

import json
import socket
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from uuid import UUID, uuid4

import anyio
import pytest
from fastapi import Request
from fastapi.responses import JSONResponse
from sqlalchemy import func, select, text, update
from sqlalchemy.orm import Session

from preloop.api.endpoints import agent_panel
from preloop.api.endpoints import openai_gateway as routes
from preloop.models import models
from preloop.models.crud import agent_reservation as ledger
from preloop.models.crud import (
    agent_settings,
    crud_ai_model,
    crud_api_key,
    crud_api_usage,
    flow_conversation,
)
from preloop.plugins.base import get_plugin_manager
from preloop.services import builtin_conversation as agent
from preloop.services import model_gateway_budget_enforcer as budget
from preloop.services import (
    agent_guide,
    agent_plans,
    ai_model_provider,
    openai_gateway,
)
from preloop.services.flow_runtime_token import create_flow_runtime_token
from preloop.services.model_gateway_auth import ModelGatewayAuthContext
from preloop.services.model_gateway_budget_enforcer import ModelGatewayBudgetEnforcer
from preloop.services.model_gateway_errors import ModelGatewayAPIError

from tests.services.test_agent_built_in_model import set_aside_ambient_defaults
from tests.services.test_agent_hold_sessions import live  # noqa: F401
from tests.services.test_agent_injection import Fixture

PATH = "/openai/v1/chat/completions"
#: 100 prompt and 5 completion tokens at the test tariff.
MEASURED = Decimal("0.000036")


class Provider:
    """A local OpenAI-compatible server that follows a script, then answers."""

    def __init__(self) -> None:
        """Start listening on a free loopback port."""
        self.script: list[Any] = []
        self.bodies: list[dict[str, Any]] = []
        #: Added to the reported counters, for example cached tokens.
        self.details: dict[str, Any] = {}
        self.release = threading.Event()
        provider = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args: Any) -> None:
                """Keep the test output clean."""

            def do_POST(self) -> None:  # noqa: N802 - HTTP handler protocol
                provider.serve(self)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.server.server_port}/v1"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def stop(self) -> None:
        """Stop listening, so that the next connection is refused.

        The accept loop ends first. On Linux a socket closed while a thread
        still polls it accepts connections until that poll returns, and a
        request sent on one of those is reset, which is not a refusal.
        """
        self.server.shutdown()
        self.server.server_close()

    def serve(self, http: BaseHTTPRequestHandler) -> None:
        """Answer one request as the next step of the script says."""
        size = int(http.headers["content-length"])
        self.bodies.append(json.loads(http.rfile.read(size)))
        step = self.script.pop(0) if self.script else "ok"
        http.close_connection = True
        if step == "drop":
            http.connection.shutdown(socket.SHUT_RDWR)
            return
        if step == "hang":
            self.release.wait(10)
            return
        if isinstance(step, int):
            body = json.dumps({"error": {"message": "Synthetic failure"}}).encode()
            http.send_response(step)
            http.send_header("content-type", "application/json")
            http.send_header("content-length", str(len(body)))
            http.end_headers()
            http.wfile.write(body)
            return
        http.send_response(200)
        http.send_header("content-type", "text/event-stream")
        http.end_headers()
        base = {
            "id": "sample",
            "object": "chat.completion.chunk",
            "created": 1,
            "model": self.bodies[-1]["model"],
        }

        def send(**fields: Any) -> None:
            http.wfile.write(f"data: {json.dumps({**base, **fields})}\n\n".encode())
            http.wfile.flush()

        usage = {
            "prompt_tokens": 100,
            "completion_tokens": 5,
            "total_tokens": 105,
            **self.details,
        }
        stop = {"index": 0, "delta": {}, "finish_reason": "stop"}
        if step == "alive":
            http.wfile.write(b": keep-alive\n\n")
        text = {"index": 0, "delta": {"role": "assistant", "content": "Hello"}}
        send(choices=[text])
        if step == "cut":
            http.connection.shutdown(socket.SHUT_RDWR)
            return
        if step == "stall":
            self.release.wait(10)
        if step == "together":
            # Some providers count in the chunk that ends the answer.
            send(choices=[stop], usage=usage)
        else:
            send(choices=[stop])
        if step not in {"uncounted", "together"}:
            send(choices=[], usage=usage)
        http.wfile.write(b"data: [DONE]\n\n")


class Chat:
    """One live conversation of the agent on the deployment's model."""

    def __init__(self, fx: Fixture, model: models.AIModel, provider: Provider) -> None:
        """Start the conversation and mint its runtime credential."""
        self.fx, self.model, self.provider = fx, model, provider
        self.bind(fx.start("Which agents run here?"))
        fx.db.commit()

    def bind(self, row: models.FlowConversation) -> None:
        """Hold the credential of this conversation's or workspace's run."""
        self.row, fx, model = row, self.fx, self.model
        flow = fx.db.get(models.Flow, self.row.flow_id)
        run = fx.db.get(models.FlowExecution, self.row.execution_id)
        assert flow and run and run.runtime_attempt_id
        assert flow.ai_model_id == model.id
        self.token, self.key_id = create_flow_runtime_token(
            fx.db,
            flow=flow,
            execution_id=self.row.execution_id,
            attempt_id=UUID(str(run.runtime_attempt_id)),
            owner_user_id=str(self.row.owner_user_id),
        )

    def body(
        self, text: str = "Which agents run here?", **fields: Any
    ) -> dict[str, Any]:
        """Build a streaming request as the pinned client sends it."""
        return {
            "model": agent.effective_gateway_alias(self.model),
            "messages": [{"role": "user", "content": text}],
            "max_tokens": 32000,
            "stream": True,
            "stream_options": {"include_usage": True},
            **fields,
        }

    def ask(self, text: str = "Which agents run here?", **fields: Any) -> Any:
        """Send one model request through the real route."""
        return self.fx.client.post(
            PATH,
            json=self.body(text, **fields),
            headers={"Authorization": f"Bearer {self.token}"},
        )

    def service(self) -> openai_gateway.OpenAIGatewayService:
        """Open the gateway below the route, to stop a request half way."""
        key = crud_api_key.get(
            self.fx.db, id=self.key_id, account_id=str(self.row.account_id)
        )
        assert key
        return openai_gateway.OpenAIGatewayService(
            self.fx.db,
            ModelGatewayAuthContext(token="", api_key=key, user=self.fx.user),
            budget_enforcer=ModelGatewayBudgetEnforcer(),
        )

    def holds(self) -> list[models.AgentReservation]:
        """Read this person's committed holds, oldest first."""
        self.fx.db.rollback()
        entry = models.AgentReservation
        query = select(entry).filter_by(owner_user_id=self.fx.user.id)
        return list(self.fx.db.scalars(query.order_by(entry.created_at)))

    def totals(self) -> tuple[Decimal, Decimal]:
        """Read what is spent and what is held today."""
        self.fx.db.rollback()
        return ledger.day_totals(self.fx.db, self.row.account_id, self.fx.user.id)


@pytest.fixture
def provider() -> Iterator[Provider]:
    """Run the local provider for one test."""
    server = Provider()
    yield server
    server.release.set()
    server.stop()


@pytest.fixture
def chat(
    live: Fixture,  # noqa: F811
    provider: Provider,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[Chat]:
    """Give a committed account the deployment's model and one conversation."""
    monkeypatch.setenv("PRELOOP_AGENT_ROLLOUT", "all")
    monkeypatch.setenv("PRELOOP_AGENT_DAILY_USD", "1")
    monkeypatch.setattr(openai_gateway, "_sleep_before_upstream_retry", lambda _: None)
    monkeypatch.setattr(
        "preloop.services.built_in_models.built_in_models_enabled", lambda: True
    )
    db = live.db
    account_id = live.user.account_id
    aside = [
        row.id
        for row in db.scalars(
            select(models.AIModel).filter_by(account_id=None, is_default=True)
        )
    ]
    set_aside_ambient_defaults(db)
    live.model.is_default = False
    name = f"hosted-{uuid4().hex[:8]}"
    model = crud_ai_model.create_with_account(
        db,
        obj_in={
            "name": "Hosted example",
            "provider_name": "openai",
            "model_identifier": name,
            "api_key": "example-key",
            "is_default": True,
            "model_parameters": {},
            "meta_data": {
                "gateway": {"enabled": True, "responses_api": "transcode"},
                "hosted_metering": {
                    "text_context_bound_verified": True,
                    "fixed_provider": "openai",
                    "fixed_api_base": provider.url,
                    "fixed_model_identifier": name,
                    "max_input_tokens": 1_000_000,
                    "max_output_tokens": 65_536,
                    "input_usd_per_million": "0.30",
                    "output_usd_per_million": "1.20",
                    "request_usd": 0,
                },
            },
        },
    )
    # Set past the endpoint checks, which refuse loopback for real users.
    monkeypatch.setattr(
        ai_model_provider, "validate_gateway_api_endpoint", lambda _: None
    )
    model.api_endpoint = provider.url
    db.commit()
    identifier = model.id
    live.app.include_router(routes.router, prefix="/openai/v1")
    table = live.app.router.routes
    earlier = table[:]
    live.app.include_router(agent_panel.router, prefix="/api/v1")
    # The panel comes first in the application too: its paths are narrower.
    table[:] = table[len(earlier) :] + earlier

    @live.app.exception_handler(ModelGatewayAPIError)
    async def refused(_: Request, exc: ModelGatewayAPIError) -> JSONResponse:
        """Render refusals as the application does."""
        return JSONResponse(exc.to_payload(), exc.status_code, exc.response_headers())

    try:
        yield Chat(live, model, provider)
    finally:
        db.rollback()
        # Deleting the live account would leave committed receipts with no owner.
        crud_api_usage.delete_where_in(db, column="account_id", values=[account_id])
        db.execute(
            update(models.Flow)
            .where(models.Flow.ai_model_id == identifier)
            .values(ai_model_id=None)
        )
        row = db.get(models.AIModel, identifier)
        if row:
            db.delete(row)
        db.execute(
            update(models.AIModel)
            .where(models.AIModel.id.in_(aside))
            .values(is_default=True)
        )
        db.commit()


EXITS = {
    "answered": (["ok"], 200, [MEASURED]),
    "counted with the end": (["together"], 200, [MEASURED]),
    "kept alive": (["alive"], 200, [MEASURED]),
    "rejected": ([400], 400, [0]),
    "unauthorized": ([401], 401, [0]),
    "rate limited": ([429, 429, 429], 429, [0, 0, 0]),
    "unavailable": ([503, 503, 503], None, [0, 0, 0]),
    "retried": ([503], 200, [0, MEASURED]),
    "dropped before an answer": (["drop"], None, [None]),
    "cut off while answering": (["cut"], 200, [None]),
    "answered without a count": (["uncounted"], 200, [None]),
}


@pytest.mark.parametrize("name", EXITS)
def test_every_provider_outcome_ends_the_hold(chat: Chat, name: str) -> None:
    """A refusal costs nothing. An uncertain attempt costs its bound, once."""
    script, status, charges = EXITS[name]
    chat.provider.script = list(script)
    answer = chat.ask()
    assert answer.status_code == status or (status is None and answer.is_server_error)
    holds = chat.holds()
    assert len(chat.provider.bodies) == len(holds) == len(charges)
    for hold, charge in zip(holds, charges, strict=True):
        assert hold.measured == (hold.maximum if charge is None else charge)
    assert chat.totals()[1] == 0
    assert chat.ask().status_code == 200


#: What compatible providers add to the three counters.
DETAILS: dict[str, dict[str, Any]] = {
    "plain": {},
    "cached": {"prompt_tokens_details": {"cached_tokens": 80}},
    "itemized": {
        "prompt_tokens_details": {"cached_tokens": 80, "text_tokens": 20},
        "completion_tokens_details": {"reasoning_tokens": 2, "text_tokens": 3},
    },
    "own names": {"prompt_cache_hit_tokens": 80, "prompt_cache_miss_tokens": 20},
}


@pytest.mark.parametrize("vendor", ["openai", "qwen", "example-vendor"])
@pytest.mark.parametrize("details", DETAILS)
def test_reported_usage_is_the_charge(chat: Chat, vendor: str, details: str) -> None:
    """Neither the provider's name nor its extra counters turn into the bound."""
    db, model = chat.fx.db, chat.model
    model.provider_name = vendor
    metering = {**model.meta_data["hosted_metering"], "fixed_provider": vendor}
    model.meta_data = {**model.meta_data, "hosted_metering": metering}
    db.commit()
    chat.provider.details = DETAILS[details]
    answer = chat.ask()
    assert answer.status_code == 200 and "Hello" in answer.text
    (hold,) = chat.holds()
    assert hold.measured == MEASURED < hold.maximum
    recorded = db.scalars(
        select(models.ApiUsage).filter_by(flow_execution_id=chat.row.execution_id)
    ).all()
    assert [(row.prompt_tokens, row.completion_tokens) for row in recorded] == [
        (100, 5)
    ]


class Meter:
    """The interface of a deployment's hosted meter, on its real table.

    ``covers`` is whether it meters this account, ``settles`` whether it can
    confirm what a request cost.
    """

    def __init__(self, db: Session, covers: bool, settles: bool = True) -> None:
        self.db, self.covers, self.settles = db, covers, settles
        self.rows: list[UUID] = []

    def applies(self, model: Any) -> bool:
        """Know the built-in model whether or not the account is covered."""
        return True

    def prepare(self, db: Session, *, account_id: Any, **kwargs: Any) -> Any:
        """Commit one reservation per attempt, or nothing for this account."""
        if not self.covers:
            return None
        row = models.HostedSpendReservation(
            account_id=account_id,
            operation_key=str(uuid4()),
            period=datetime.now(UTC).date().replace(day=1),
            reserved=Decimal("0.05"),
            status="dispatched",
        )
        db.add(row)
        db.commit()
        self.rows.append(row.id)
        return Metered(self, db, row.id)


class Metered:
    """One metered attempt that counts the stream the gateway reads."""

    def __init__(self, meter: Meter, db: Session, identifier: UUID) -> None:
        self.meter, self.db, self.identifier = meter, db, identifier

    def invoke(self, operation: Callable[[], Any], *, stream: bool) -> Any:
        """Send the request and settle once its stream is read."""
        return self.read(operation())

    def read(self, source: Any) -> Iterator[Any]:
        """Pass every chunk on and keep the last usage."""
        usage = None
        for chunk in source:
            usage = getattr(chunk, "usage", None) or usage
            yield chunk
        row = self.db.get(models.HostedSpendReservation, self.identifier)
        assert row and usage
        if self.meter.settles:
            row.actual = (
                usage.prompt_tokens * Decimal("0.30")
                + usage.completion_tokens * Decimal("1.20")
            ) / 1_000_000
        row.status = "settled" if self.meter.settles else "recovery_required"
        self.db.commit()


@pytest.mark.parametrize("details", ["plain", "cached"])
@pytest.mark.parametrize("path", ["not covered", "covered", "covered, unconfirmed"])
def test_answers_cost_their_usage_with_and_without_the_meter(
    chat: Chat, monkeypatch: pytest.MonkeyPatch, path: str, details: str
) -> None:
    """Whoever counts, an answered request costs what it used."""
    db = chat.fx.db
    model = chat.model
    model.provider_name = "example-vendor"
    metering = {
        **model.meta_data["hosted_metering"],
        "fixed_provider": "example-vendor",
    }
    model.meta_data = {**model.meta_data, "hosted_metering": metering}
    db.commit()
    meter = Meter(db, path != "not covered", path == "covered")
    manager = get_plugin_manager()
    original = type(manager).get_service.__get__(manager)
    monkeypatch.setattr(
        manager,
        "get_service",
        lambda name: meter if name == "hosted_spend" else original(name),
    )
    chat.provider.details = DETAILS[details]
    assert chat.ask().status_code == 200
    (hold,) = chat.holds()
    assert hold.measured == MEASURED < hold.maximum
    assert len(meter.rows) == (path != "not covered")
    # What is still unknown is never free, on either path.
    chat.provider.script = ["cut"]
    chat.ask()
    if path == "not covered":
        last = chat.holds()[-1]
        assert last.measured == last.maximum


def test_unreachable_provider_costs_nothing(chat: Chat) -> None:
    """No connection means no request, however often it is tried."""
    chat.provider.stop()
    assert chat.ask().is_server_error
    assert chat.holds() and chat.totals() == (0, 0)


def test_silent_provider_ends_within_the_limit(
    chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A provider that never answers is given up once, not three times."""
    monkeypatch.setattr(budget, "AGENT_UPSTREAM_SECONDS", 0.3)
    chat.provider.script = ["hang"]
    started = time.monotonic()
    assert chat.ask().is_server_error
    assert time.monotonic() - started < 5
    (hold,) = chat.holds()
    assert hold.measured == hold.maximum and len(chat.provider.bodies) == 1


@pytest.mark.parametrize("version", ["2.3", "2.4"])
@pytest.mark.parametrize("leaves", ["before the first byte", "while reading", "slowly"])
def test_leaving_client_ends_the_hold(
    chat: Chat, monkeypatch: pytest.MonkeyPatch, version: str, leaves: str
) -> None:
    """A stream is over when its reader is gone or takes too long."""
    if leaves == "slowly":
        monkeypatch.setattr(budget, "AGENT_REQUEST_SECONDS", 0.4)
    service = chat.service()
    response = routes._streaming_with_gateway_warnings(
        service.stream_chat_completion(chat.body()), service
    )
    assert chat.totals()[1] > 0
    gone = anyio.Event()

    async def send(message: Any) -> None:
        """Fail or stall like a connection whose reader is gone."""
        first = message["type"] == "http.response.start"
        if leaves == "slowly":
            await anyio.sleep(0 if first else 10)
        elif leaves == "before the first byte" or not first:
            gone.set()
            if version == "2.4":
                raise OSError("closed")
            await anyio.sleep(10)

    async def receive() -> Any:
        """Report the disconnect as older servers do."""
        await gone.wait()
        return {"type": "http.disconnect"}

    async def serve() -> None:
        scope = {"type": "http", "asgi": {"spec_version": version}}
        with anyio.fail_after(5):
            try:
                await response(scope, receive, send)
            except Exception as exc:
                assert type(exc).__name__ == "ClientDisconnect"

    anyio.run(serve)
    (hold,) = chat.holds()
    assert hold.measured == hold.maximum


def test_stop_ends_the_hold_and_the_next_message_is_answered(chat: Chat) -> None:
    """Stop drops the model request, which settles it. The conversation goes on."""
    service = chat.service()
    stream = service.stream_chat_completion(chat.body())
    next(iter(stream))
    assert chat.totals()[1] > 0
    path = f"/api/v1/agent/conversations/{chat.row.id}"
    stopped = chat.fx.client.post(f"{path}/stop")
    assert stopped.status_code == 200, stopped.text
    # The workspace aborts its session, so the client of this stream goes away.
    stream.close()
    (hold,) = chat.holds()
    assert hold.measured == hold.maximum and chat.totals()[1] == 0
    _report(chat, error=False, interrupted=True)
    body = {
        "message": "Go on",
        "request_id": str(uuid4()),
        "model_id": str(chat.model.id),
    }
    assert chat.fx.client.post(f"{path}/messages", json=body).status_code == 200
    assert chat.ask().status_code == 200 and chat.totals()[1] == 0


def test_workspace_without_a_message_holds_nothing(chat: Chat) -> None:
    """It cannot ask the model before Send. After it, a request is an ordinary one."""
    path = "/api/v1/agent"
    body = {"model_id": str(chat.model.id)}
    prepared = chat.fx.client.post(f"{path}/workspace", json=body)
    assert prepared.status_code == 200 and prepared.json()["workspace_id"]
    row = flow_conversation.get(
        chat.fx.db, UUID(prepared.json()["workspace_id"]), chat.row.account_id
    )
    assert row and row.state == flow_conversation.WARM
    chat.bind(row)
    chat.fx.db.commit()
    assert chat.ask().is_client_error
    assert not chat.provider.bodies and not chat.holds()
    first = {
        **body,
        "message": "Which agents run here?",
        "request_id": str(uuid4()),
        "workspace_id": str(row.id),
    }
    sent = chat.fx.client.post(f"{path}/conversations", json=first)
    assert sent.status_code == 200 and sent.json()["id"] == str(row.id)
    assert chat.ask().status_code == 200
    assert chat.totals() == (MEASURED, 0)


def test_failure_before_sending_costs_nothing(
    chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A gateway error or a refused charge never reaches the provider."""

    class Refusing:
        """Meter whose own balance cannot be read."""

        def __getattr__(self, name: str) -> Callable[..., Any]:
            """Admit the model, then refuse to charge for a request."""
            return self.prepare if name == "prepare" else lambda *a, **k: True

        def prepare(self, db: Session, **kwargs: Any) -> None:
            """Refuse with the status of an outage."""
            raise ModelGatewayAPIError(
                provider="openai", status_code=503, message="Balance unavailable"
            )

    manager = get_plugin_manager()
    original = type(manager).get_service.__get__(manager)
    with monkeypatch.context() as patch:
        patch.setattr(
            manager,
            "get_service",
            lambda name: Refusing() if name == "hosted_spend" else original(name),
        )
        assert chat.ask().status_code == 503
    with monkeypatch.context() as patch:

        def broken(self: Any, *args: Any, **kwargs: Any) -> None:
            raise RuntimeError("Synthetic gateway failure")

        patch.setattr(
            openai_gateway.OpenAIGatewayService, "_build_completion_kwargs", broken
        )
        with pytest.raises(ModelGatewayAPIError, match="Synthetic"):
            chat.service().stream_chat_completion(chat.body())
    assert not chat.provider.bodies
    assert chat.holds() and chat.totals() == (0, 0)
    assert chat.ask().status_code == 200


def test_broken_transaction_does_not_keep_the_hold(
    chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The hold ends even when the request left its session unusable."""

    def broken(self: Any, *args: Any, **kwargs: Any) -> None:
        """Fail inside the transaction and leave it open."""
        self.db.execute(text("select 1 / 0"))

    monkeypatch.setattr(
        openai_gateway.OpenAIGatewayService, "_build_completion_kwargs", broken
    )
    with pytest.raises(ModelGatewayAPIError):
        chat.service().stream_chat_completion(chat.body())
    assert chat.holds() and chat.totals() == (0, 0)


def test_unfinished_hold_expires_and_can_still_settle(
    chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A gateway that died leaves a hold no request can still be using."""
    longest = budget.AGENT_REQUEST_SECONDS + budget.AGENT_UPSTREAM_SECONDS
    assert longest < ledger.HOLD_SECONDS
    db, service = chat.fx.db, chat.service()
    key = budget.reserve_agent_request(
        db, service.auth_context, chat.model, chat.body("x" * 30_000)
    )
    assert key
    (hold,) = chat.holds()
    amount = hold.maximum
    policy = agent_settings.get(db, chat.row.account_id)
    policy.daily_usd = amount * Decimal("1.5")
    db.commit()
    refused = chat.ask()
    assert refused.status_code == 429 and refused.headers["retry-after"] == "5"
    assert "in progress" in refused.json()["error"]["message"]
    state = chat.fx.state()
    assert state["reason"] == "daily_cap" and state["cap_resets_at"] is None
    assert (Decimal(state["spent_usd"]), Decimal(state["reserved_usd"])) == (0, amount)
    # Send says so too.
    send = {
        "message": "Which agents run here?",
        "request_id": str(uuid4()),
        "model_id": str(chat.model.id),
    }
    refused = chat.fx.client.post("/api/v1/agent/conversations", json=send)
    assert refused.status_code == 403
    assert refused.json()["detail"] == flow_conversation.TURN_FAILURES["daily_held"]
    # A limit below one request is neither used up nor held.
    policy.daily_usd = Decimal("0.001")
    db.commit()
    refused = chat.fx.client.post("/api/v1/agent/conversations", json=send)
    assert refused.status_code == 403 and "lower than" in refused.json()["detail"]
    policy.daily_usd = amount * Decimal("1.5")
    db.commit()
    hold.created_at -= timedelta(seconds=ledger.HOLD_SECONDS + 1)
    db.commit()
    assert chat.totals() == (0, 0)
    assert chat.ask().status_code == 200
    ledger.settle(db, key, Decimal("0.001"))
    ledger.settle(db, key, Decimal("0.002"))
    assert chat.totals() == (MEASURED + Decimal("0.001"), 0)


def test_other_request_shapes_end_their_hold(
    chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Complete answers and unsupported adapters follow the same rule."""
    chat.provider.script = [503, 503, 503]
    assert chat.ask(stream=False, stream_options=None).is_server_error
    assert len(chat.holds()) == 3 and chat.totals() == (0, 0)
    assert all(body["max_tokens"] == 8192 for body in chat.provider.bodies)
    embedding = {"model": chat.body()["model"], "input": "Which agents run here?"}
    headers = {"Authorization": f"Bearer {chat.token}"}
    chat.provider.script = [400, "hang"]
    path = "/openai/v1/embeddings"
    refused = chat.fx.client.post(path, json=embedding, headers=headers)
    assert refused.is_client_error and chat.totals() == (0, 0)
    monkeypatch.setattr(budget, "AGENT_UPSTREAM_SECONDS", 0.3)
    started = time.monotonic()
    silent = chat.fx.client.post(path, json=embedding, headers=headers)
    assert silent.is_server_error and time.monotonic() - started < 8
    hold = chat.holds()[-1]
    assert hold.measured == hold.maximum and chat.totals()[1] == 0


def _report(chat: Chat, **fields: Any) -> None:
    """End the turn as the workspace driver does."""
    flow_conversation.runtime_turn(
        chat.fx.db,
        chat.fx.db.merge(chat.row),
        **{
            "turn": 1,
            "answer": "",
            "finished": True,
            "error": True,
            "keep": True,
            **fields,
        },
    )


def _say(chat: Chat, text: str = "Go on") -> Any:
    """Send a follow-up the way the panel does."""
    body = {
        "request_id": str(uuid4()),
        "model_id": str(chat.model.id),
        "message": text,
    }
    return chat.fx.client.post(
        f"/api/v1/agent/conversations/{chat.row.id}/messages", json=body
    )


def _events(chat: Chat) -> dict[str, Any]:
    """Read what the panel shows for this conversation."""
    answer = chat.fx.client.get(f"/api/v1/agent/conversations/{chat.row.id}/events")
    assert answer.status_code == 200, answer.text
    return dict(answer.json())


def test_failed_turn_leaves_room_for_the_next(chat: Chat) -> None:
    """Two requests open together, one fails, and the person can go on."""
    chat.provider.script = [503, 503, 503]
    with ThreadPoolExecutor(2) as pool:
        opening = pool.map(
            chat.ask, ["Name this conversation", "Which agents run here?"]
        )
        statuses = [answer.status_code for answer in opening]
    # Neither is refused because of the other.
    assert 429 not in statuses and len(statuses) == 2
    assert chat.totals()[1] == 0
    _report(chat, reason="model_unavailable")
    events = _events(chat)
    assert events["state"] == "waiting" and not events["pending_turn"]
    assert events["messages"][-1]["status"] == "failed"
    assert "could not be reached" in events["notice"]
    assert chat.fx.state()["available"]
    # The same conversation takes the next message, and its workspace answers.
    before = chat.row.execution_id
    sent = _say(chat)
    assert sent.status_code == 200, sent.text
    assert sent.json()["state"] == "working" and sent.json()["turns"] == 2
    assert sent.json()["execution_id"] == str(before)
    answer = chat.ask()
    assert answer.status_code == 200 and "Hello" in answer.text


def test_full_day_is_refused_before_and_after_send(chat: Chat) -> None:
    """Both the panel and a running turn say why, and when it resets."""
    assert chat.ask().status_code == 200
    db = chat.fx.db
    (hold,) = chat.holds()
    opening = budget.opening_agent_cost(chat.model)
    hold.measured = 1 - opening
    db.commit()
    assert chat.fx.state()["available"]
    hold.measured = 1 - opening + Decimal("0.000001")
    db.commit()
    state = chat.fx.state()
    assert not state["available"] and state["reason"] == "daily_cap"
    now = datetime.now(UTC)
    resets = datetime.fromisoformat(state["cap_resets_at"])
    assert resets.time() == datetime.min.time() and now < resets
    assert resets - now <= timedelta(days=1)
    assert Decimal(state["reserved_usd"]) == 0

    body = {
        "request_id": str(uuid4()),
        "model_id": str(chat.model.id),
        "message": "Which agents run here?",
    }
    refused = chat.fx.client.post("/api/v1/agent/conversations", json=body)
    assert refused.status_code == 403
    assert "resets at midnight UTC" in refused.json()["detail"]
    assert "Models" in refused.json()["detail"]
    # Some of the amount is left, so nobody is told that it is used up.
    assert "used up" not in refused.json()["detail"]

    running = chat.ask("x" * 40_000)
    assert running.status_code == 429
    assert 0 < int(running.headers["retry-after"]) <= 86_401
    _report(chat, reason="daily_cap")
    events = _events(chat)
    assert events["state"] == "waiting"
    assert events["notice"] == flow_conversation.TURN_FAILURES["daily_cap"]
    # The stopped run knows less than its turn and must not replace the reason.
    run = db.get(models.FlowExecution, chat.row.execution_id)
    run.status, run.error_message = "FAILED", "PRELOOP_CONVERSATION_FAILED OSError"
    db.commit()
    assert _events(chat)["notice"] == flow_conversation.TURN_FAILURES["daily_cap"]
    refused = _say(chat)
    assert refused.status_code == 403 and "midnight UTC" in refused.json()["detail"]
    # The day has room again, for example after an admin raised the amount.
    hold.measured = Decimal(0)
    db.commit()
    sent = _say(chat)
    assert sent.status_code == 200, sent.text
    assert sent.json()["id"] == str(chat.row.id) and sent.json()["turns"] == 2


def test_follow_up_the_day_cannot_fund_is_refused_before_it_is_admitted(
    chat: Chat,
) -> None:
    """Room for a short first request is not room for a long conversation."""
    db = chat.fx.db
    chat.provider.details = {"prompt_tokens": 20_000}
    assert chat.ask("x" * 60_000).status_code == 200
    _report(chat, answer="Hello", error=False)
    (hold,) = chat.holds()
    opening = budget.opening_agent_cost(chat.model)
    assert hold.maximum > opening
    hold.measured = 1 - (hold.maximum + opening) / 2
    db.commit()
    assert chat.fx.state()["available"]
    runs = db.scalar(select(func.count(models.FlowExecution.id)))
    started = time.monotonic()
    refused = _say(chat)
    assert time.monotonic() - started < 1
    assert refused.status_code == 403
    assert refused.json()["detail"] == flow_conversation.TURN_FAILURES["daily_cap"]
    events = _events(chat)
    assert (events["state"], events["turns"]) == ("waiting", 1)
    assert events["messages"][0]["answer"] == "Hello"
    assert db.scalar(select(func.count(models.FlowExecution.id))) == runs
    # A new conversation sends less, and the amount still has room for it.
    assert chat.fx.state()["available"]


def test_long_first_message_the_day_cannot_fund_starts_nothing(chat: Chat) -> None:
    """The words count toward the first request, before a workspace starts."""
    db = chat.fx.db
    text = "x" * 60_000
    assert chat.ask().status_code == 200
    (hold,) = chat.holds()
    opening = budget.opening_agent_cost(chat.model)
    needed = budget.opening_agent_cost(chat.model, message=text)
    hold.measured = 1 - (opening + needed) / 2
    db.commit()
    assert chat.fx.state()["available"]
    rows = db.scalar(select(func.count(models.FlowConversation.id)))

    def start(message: str) -> Any:
        return chat.fx.client.post(
            "/api/v1/agent/conversations",
            json={
                "request_id": str(uuid4()),
                "model_id": str(chat.model.id),
                "message": message,
            },
        )

    refused = start(text)
    assert refused.status_code == 403, refused.text
    assert refused.json()["detail"] == flow_conversation.TURN_FAILURES["daily_cap"]
    # Neither a conversation nor a reading of the message was paid for.
    assert db.scalar(select(func.count(models.FlowConversation.id))) == rows
    assert len(chat.holds()) == 1
    assert start("Which agents run here?").status_code == 200


def test_long_answer_counts_toward_the_next_request(chat: Chat) -> None:
    """The next request sends the last answer back."""
    db = chat.fx.db
    answer = "y" * 40_000
    chat.provider.details = {"prompt_tokens": 20_000}
    assert chat.ask("x" * 60_000).status_code == 200
    _report(chat, answer=answer, error=False)
    (hold,) = chat.holds()
    opening = budget.opening_agent_cost(chat.model)
    more = budget.opening_agent_cost(chat.model, message=answer) - opening
    # Room for the last request again, but not with its answer.
    hold.measured = 1 - hold.maximum - more / 2
    db.commit()
    refused = _say(chat)
    assert refused.status_code == 403, refused.text
    assert refused.json()["detail"] == flow_conversation.TURN_FAILURES["daily_cap"]
    hold.measured = 1 - hold.maximum - more * 2
    db.commit()
    assert _say(chat).status_code == 200


def test_conversation_keeps_its_size_after_midnight(chat: Chat) -> None:
    """The earlier turns are sent again on the next day as well."""
    db = chat.fx.db
    chat.provider.details = {"prompt_tokens": 20_000}
    assert chat.ask("x" * 60_000).status_code == 200
    assert chat.ask().status_code == 200
    _report(chat, answer="Hello", error=False)
    hold, today = chat.holds()
    yesterday = datetime.now(UTC) - timedelta(days=1)
    hold.day, hold.created_at = yesterday.date(), yesterday
    row = db.get(models.FlowConversation, chat.row.id)
    row.created_at = yesterday
    opening = budget.opening_agent_cost(chat.model)
    # Another conversation of the same person spent this today.
    today.conversation_id = uuid4()
    today.measured = 1 - (hold.maximum + opening) / 2
    db.commit()
    assert chat.fx.state()["available"]
    refused = _say(chat)
    assert refused.status_code == 403, refused.text
    assert refused.json()["detail"] == flow_conversation.TURN_FAILURES["daily_cap"]


def test_turn_in_line_is_refused_once_the_day_is_full(chat: Chat) -> None:
    """Nobody waits for a workspace that could only refuse them."""
    db = chat.fx.db
    assert chat.ask().status_code == 200
    other = chat.fx.start("Name what waits for me")
    db.commit()
    run = db.get(models.FlowExecution, other.execution_id)
    run.status, run.orchestrator_worker_id = "PENDING", None
    run.launch_requested_at = run.agent_session_reference = None
    db.commit()
    first = db.merge(chat.row)
    # Room is left: the turn keeps its place.
    agent.release_unfunded(db, first)
    db.refresh(other)
    assert other.state == "starting"
    (hold,) = chat.holds()
    hold.measured = Decimal(1)
    db.commit()
    agent.release_unfunded(db, first)
    db.refresh(other)
    db.refresh(run)
    assert other.state == "stopped" and not other.end_requested
    assert other.notice == flow_conversation.TURN_FAILURES["daily_cap"]
    assert run.status not in {"PENDING", "STARTING", "RUNNING", "INITIALIZING"}
    (turn,) = flow_conversation.messages(db, other.id)
    assert turn.status == "failed" and turn.text == "Name what waits for me"


def test_last_request_of_a_turn_is_its_answer(chat: Chat) -> None:
    """The person gets what was found and a next step, not a refusal."""
    limit = agent_plans.LIMITS.model_requests
    tool = {"type": "function", "function": {"name": "search", "parameters": {}}}
    assert flow_conversation.count_turn(
        chat.fx.db, chat.row.id, 1, "model_requests", limit=limit, amount=limit - 2
    )
    assert chat.ask(tools=[tool]).status_code == 200
    earlier = chat.provider.bodies[-1]
    assert len(earlier["messages"]) == 1 and "tool_choice" not in earlier
    # A failed attempt is repeated as it was, without counting again.
    chat.provider.script = [503]
    assert chat.ask(tools=[tool]).status_code == 200
    for sent in chat.provider.bodies[-2:]:
        assert sent["tool_choice"] == "none" and sent["tools"] == [tool]
        assert [m["content"] for m in sent["messages"]] == [
            "Which agents run here?",
            budget.LAST_STEP,
        ]
    refused = chat.ask(tools=[tool])
    assert refused.is_client_error
    assert "limit of model requests" in refused.json()["error"]["message"]
    _report(chat, reason="request_limit", answer="You have two agents.")
    events = _events(chat)
    assert events["state"] == "waiting"
    assert events["messages"][-1]["answer"] == "You have two agents."
    assert "Ask again to go on" in events["notice"]


def test_run_that_dies_silently_is_shown_as_failed(chat: Chat) -> None:
    """A workspace that could not report its end is not shown as working."""
    assert _events(chat)["state"] in {"starting", "working"}
    db = chat.fx.db
    run = db.get(models.FlowExecution, chat.row.execution_id)
    run.status, run.error_message = "FAILED", "PRELOOP_CONVERSATION_FAILED HTTPError"
    run.runtime_launch_name = "example"
    db.commit()
    events = _events(chat)
    assert events["state"] == "stopped"
    assert events["messages"][-1]["status"] == "failed"
    assert "Ask again" in events["notice"]
    db.expire_all()
    # Reading changes nothing.
    row = db.get(models.FlowConversation, chat.row.id)
    assert row.state in {"starting", "working"}
    # The next message starts a new workspace that is told what came before.
    lost = row.execution_id
    sent = _say(chat, "And now?")
    assert sent.status_code == 200, sent.text
    assert sent.json()["id"] == str(chat.row.id)
    assert sent.json()["execution_id"] != str(lost)
    assert [m["status"] for m in sent.json()["messages"]] == ["failed", "pending"]
    db.expire_all()
    told = agent_guide.history(db, db.get(models.FlowConversation, chat.row.id))
    assert "Person: Which agents run here?\n\nYou: (no answer)" in told
    assert "And now?" not in told


@pytest.mark.parametrize(
    "text", ["a", "é", "\u0344", "\ufdfa", "\U0001f600", "\x00", '"', "\ud7a3", "語"]
)
def test_body_bounds_its_tokens(text: str) -> None:
    """A token covers a byte, and the counted body has at least that many."""
    import unicodedata

    message = {"messages": [{"role": "user", "content": text * 100}]}
    counted = budget.agent_input_bound(message, 10**9) - budget.AGENT_FRAMING_TOKENS
    for form in ("NFC", "NFD", "NFKC", "NFKD"):
        assert len(unicodedata.normalize(form, text * 100).encode()) <= counted
    assert budget.agent_input_bound(message, 50) == 50


@pytest.mark.parametrize(
    "content",
    [
        {"messages": [{"role": "user", "content": [{"type": "image_url"}]}]},
        {"messages": [{"role": "user", "content": [{"text": "a", "file": {}}]}]},
        {"input": [{"type": "item_reference", "id": "a"}]},
        {"previous_response_id": "a"},
        {"prompt": {"id": "a"}},
    ],
)
def test_content_outside_the_body_takes_the_window(content: dict[str, Any]) -> None:
    """Media and stored context can hold more tokens than their reference."""
    assert budget.agent_input_bound(content, 10**6) == 10**6

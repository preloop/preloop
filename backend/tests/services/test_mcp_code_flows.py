"""Code flow owner controls, immutable definitions and activation boundaries."""

from datetime import UTC, datetime
from hashlib import sha256
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from preloop.api.auth.jwt import create_access_token
from preloop.models import models, schemas
from preloop.models.crud import crud_flow, crud_user, mcp_code_execution, mcp_code_flow
from preloop.services.mcp_code_flows import Parameters, promote, resolve_snapshot
from pydantic import ValidationError
from sqlalchemy import Text, cast, select
from sqlalchemy.orm import Session

SOURCE = "async (tools, inputs) => tools.call('t:report', {page: inputs.page})"
ROOT = "/api/v1/mcp/code-flows"


def _execution(user: models.User, source: str = SOURCE) -> models.MCPCodeExecution:
    now = datetime.now(UTC)
    return models.MCPCodeExecution(
        id=uuid4(),
        account_id=user.account_id,
        started_at=now,
        finished_at=now,
        identity={"user_id": str(user.id), "api_key_id": "old-key"},
        source_digest=sha256(source.encode()).hexdigest(),
        mode="read",
        state="completed",
        cancel_requested=False,
        limits={"calls": 16},
        usage={"calls": 1},
        children=[
            {
                "id": "old-child",
                "sequence": 1,
                "state": "completed",
                "started_at": now.isoformat(),
                "tool_id": "t:report",
                "tool_name": "preloop_get_issue",
                "server_id": None,
                "schema_digest": "a" * 64,
                "audit_id": "old-audit",
            }
        ],
    )


def test_reviewed_flow_lifecycle(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Preview and rollback cannot grant authority or release a pending run."""
    row = _execution(test_user)
    assert mcp_code_execution.create(db_session, row)
    path = f"{ROOT}/from/{row.id}"
    body = {"name": "Weekly report", "source": SOURCE, "inputs": {"page": 2}}
    monkeypatch.delenv("PRELOOP_CODE_FLOWS", raising=False)
    assert client.post(path, json=body).status_code == 404
    monkeypatch.setenv("PRELOOP_CODE_FLOWS", "1")
    assert client.post(path, json=body).status_code == 403
    client.headers["Authorization"] = "Bearer " + create_access_token(
        {"sub": str(test_user.id)}
    )
    for invalid in (
        {"name": "No source"},
        {**body, "source": SOURCE + " "},
        {**body, "inputs": {"password": "x"}},
    ):
        assert client.post(path, json=invalid).status_code == 422
    response = client.post(path, json=body)
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    first = response.json()
    assert first["version"] == 1 and not first["is_enabled"]
    flow_id = UUID(first["flow_id"])
    path = f"{ROOT}/{flow_id}"
    flow = crud_flow.get(db_session, id=flow_id, account_id=test_user.account_id)
    assert flow and flow.agent_config == {"code_version": 1}
    assert SOURCE not in str(flow.to_dict()) and flow.allowed_mcp_tools == [
        {"tool_name": "get_issue"}
    ]
    version = models.MCPCodeFlowVersion
    sealed = db_session.scalar(
        select(cast(version.definition, Text)).where(version.flow_id == flow_id)
    )
    assert sealed.startswith("enc:v1:") and SOURCE not in sealed
    definition = mcp_code_flow.version(db_session, flow, 1)
    assert definition and "old-" not in definition and "approval" not in definition
    assert (
        mcp_code_flow.owned(
            db_session,
            flow_id=flow_id,
            account_id=test_user.account_id,
            owner_id=uuid4(),
        )
        is None
    )
    with pytest.raises(PermissionError):
        resolve_snapshot(db_session, flow, first["revision"])
    with pytest.raises(HTTPException):
        crud_flow.create(
            db_session,
            account_id=test_user.account_id,
            flow_in=schemas.FlowCreate(
                name="Unreviewed",
                prompt_template="Public",
                agent_config={},
                agent_type="mcp_code",
            ),
        )
    with pytest.raises(HTTPException):
        crud_flow.set_lifecycle(db_session, flow=flow, is_enabled=True)
    for patch in (
        schemas.FlowUpdate(is_enabled=True),
        schemas.FlowUpdate(agent_type="codex"),
    ):
        with pytest.raises(HTTPException):
            crud_flow.update(
                db_session, db_obj=flow, flow_in=patch, account_id=test_user.account_id
            )
    edit = {
        "revision": first["revision"],
        "version": 1,
        "inputs": {"page": 3},
        "schedule_config": {"type": "cron", "expr": "0 8 * * *", "timezone": "UTC"},
    }
    second = client.post(path + "/draft", json=edit).json()
    assert second["version"] == 2 and not second["is_enabled"]
    assert client.get(path + "?version=1").json()["inputs"] == {"page": 2}
    assert client.post(path + "/draft", json=edit).status_code == 409
    approval = {"revision": second["revision"], "digest": first["digest"]}
    assert client.post(path + "/activate", json=approval).status_code == 409
    approval["digest"] = second["digest"]
    with monkeypatch.context() as disabled:
        disabled.setattr(
            "preloop.models.crud.flow_decisions.account_hooks.authorize",
            lambda *args: type(
                "Decision", (), {"allowed": args[-1] != "execute_flows"}
            )(),
        )
        assert client.post(path + "/activate", json=approval).status_code == 403
    active = client.post(path + "/activate", json=approval).json()
    assert active["is_enabled"]
    assert resolve_snapshot(db_session, flow, active["revision"]).inputs == {"page": 3}
    with pytest.raises(PermissionError):
        resolve_snapshot(db_session, flow, first["revision"])
    crud_user.deactivate(db_session, user_id=test_user.id)
    with pytest.raises(PermissionError):
        resolve_snapshot(db_session, flow, active["revision"])
    crud_user.activate(db_session, user_id=test_user.id)
    revoked = client.post(
        path + "/disable", json={"revision": active["revision"]}
    ).json()
    assert not revoked["is_enabled"]
    with pytest.raises(PermissionError):
        resolve_snapshot(db_session, flow, active["revision"])
    restored = client.post(
        path + "/draft",
        json={"revision": revoked["revision"], "version": 1, "inputs": first["inputs"]},
    ).json()
    assert restored["version"] == 3 and not restored["is_enabled"]
    assert (
        restored["digest"] != first["digest"] and restored["inputs"] == first["inputs"]
    )
    assert restored["schedule_config"] is None


def test_promotion_projects_capabilities_only() -> None:
    """An approved mutation contributes a binding, never its original decision."""
    user = models.User(id=uuid4(), account_id=uuid4())
    row = _execution(user)
    row.mode = "interactive"
    row.children[0].update(
        server_id=str(uuid4()), tool_name="preloop_custom", approval_id="old-approval"
    )
    version = promote(row, user.id, SOURCE, Parameters())
    assert version.effects == {"t:report": "write"}
    assert version.allowed_tools() == [{"tool_name": "preloop_custom"}]
    assert "old-" not in version.model_dump_json()
    with pytest.raises(ValueError):
        promote(row, uuid4(), SOURCE, Parameters())
    row.children.append({**row.children[0], "schema_digest": "b" * 64})
    with pytest.raises(ValueError):
        promote(row, user.id, SOURCE, Parameters())
    row.children[0].pop("schema_digest")
    with pytest.raises(ValueError):
        promote(row, user.id, SOURCE, Parameters())
    source = "async () => ({password:'example'})"
    with pytest.raises(ValueError):
        promote(_execution(user, source), user.id, source, Parameters())
    with pytest.raises(ValidationError):
        Parameters(inputs={"page": "é" * 4096})
    with pytest.raises(ValidationError):
        Parameters(inputs={"page": {"session": "private"}})


@pytest.mark.parametrize("value", ["flow_" + "a" * 43, "eyJleGFtcGxlIn0.e30.example"])
def test_reject_recognized_credentials(value: str) -> None:
    from preloop.api.endpoints.mcp_code_flows import SaveRequest
    from preloop.services.mcp_code_flows import check_text

    with pytest.raises(ValidationError):
        SaveRequest(name=value, source=SOURCE)
    with pytest.raises(ValidationError):
        Parameters(inputs={"id": value})
    with pytest.raises(ValueError):
        check_text(f"async () => '{value}'")


def test_large_identifiers_require_strings() -> None:
    with pytest.raises(ValidationError):
        Parameters(inputs={"issue": 2**53 + 1})
    key = str(2**53 + 1)
    assert Parameters(inputs={"issue": key}).inputs["issue"] == key


def test_promote_normalized_source(test_user: models.User) -> None:
    """The preview and pinned source must match the executed bytes."""
    from preloop.services.mcp_code_contract import CodeExecute

    source = "return await tools.call('t:report', {page: inputs.page})"
    executed = CodeExecute(source=source).source
    assert executed != source
    row = _execution(test_user, executed)
    snapshot = promote(row, test_user.id, source, Parameters())
    assert snapshot.source == executed
    with pytest.raises(ValueError):
        promote(row, test_user.id, source + " + 1", Parameters())

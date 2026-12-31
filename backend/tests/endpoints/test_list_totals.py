"""List endpoints report a total and filter visibility before paging."""

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.models import crud, models
from preloop.models.schemas.flow import FlowCreate
from preloop.models.schemas.flow_execution import FlowExecutionCreate
from preloop.plugins import account_hooks


@pytest.fixture
def many_projects(
    db_session: Session, test_tracker: models.Tracker
) -> list[models.Project]:
    """Create more accessible projects than one default page holds."""
    organization = crud.crud_organization.create(
        db_session,
        obj_in={
            "name": "example-org",
            "identifier": "example-org",
            "tracker_id": test_tracker.id,
        },
    )
    crud.crud_tracker_scope_rule.create(
        db_session,
        obj_in={
            "tracker_id": test_tracker.id,
            "scope_type": "ORGANIZATION",
            "rule_type": "INCLUDE",
            "identifier": organization.identifier,
        },
    )
    return [
        crud.crud_project.create(
            db_session,
            obj_in={
                "name": f"project-{index:03d}",
                "identifier": f"project-{index:03d}",
                "organization_id": organization.id,
            },
        )
        for index in range(105)
    ]


def test_project_list_reports_total_and_pages_completely(
    client: TestClient, many_projects: list[models.Project]
) -> None:
    """The default page is capped, but the header says how many exist."""
    first = client.get("/api/v1/projects")
    assert first.status_code == 200, first.text
    assert len(first.json()) == 100
    assert first.headers["X-Total-Count"] == "105"

    rest = client.get("/api/v1/projects", params={"offset": 100})
    assert rest.status_code == 200, rest.text
    assert rest.headers["X-Total-Count"] == "105"
    seen = [row["id"] for row in first.json()] + [row["id"] for row in rest.json()]
    assert len(seen) == len(set(seen))
    assert set(seen) == {str(project.id) for project in many_projects}


@pytest.fixture
def account_flows(db_session: Session, test_user: models.User) -> list[models.Flow]:
    """Create six flows owned by the test user's account."""
    return [
        crud.crud_flow.create(
            db=db_session,
            flow_in=FlowCreate(
                name=f"{'hidden' if index % 2 else 'shown'}-flow-{index}",
                description="Example flow",
                trigger_event_source="github",
                trigger_event_types=["push"],
                prompt_template="Summarize the change",
                agent_type="openhands",
                agent_config={},
                account_id=test_user.account_id,
            ),
            account_id=test_user.account_id,
        )
        for index in range(6)
    ]


@pytest.fixture
def hide_odd_flows() -> Iterator[None]:
    """Register an authorizer that denies viewing flows named ``hidden-*``."""

    def authorizer(
        ctx: account_hooks.AuthorizationContext, action: str, resource: Any
    ) -> account_hooks.Decision | None:
        """Deny view on hidden flows and defer everything else."""
        name = getattr(resource, "name", "") or ""
        if action == account_hooks.ACTION_RESOURCE_VIEW and name.startswith("hidden"):
            return account_hooks.Decision(effect="deny")
        return None

    previous = account_hooks.get_authorizer()
    account_hooks.register_authorizer(authorizer)
    try:
        yield
    finally:
        account_hooks.register_authorizer(previous)


@pytest.mark.parametrize(
    "path,params",
    [
        ("/api/v1/flows", {}),
        ("/api/v1/flows/summary", {}),
        ("/api/v1/flows/lookup", {"purpose": "ci"}),
        ("/api/v1/flows/lookup", {"purpose": "chat"}),
        ("/api/v1/flows/lookup", {"purpose": "select"}),
    ],
)
def test_flow_lists_filter_visibility_before_paging(
    client: TestClient,
    account_flows: list[models.Flow],
    hide_odd_flows: None,
    path: str,
    params: dict[str, str],
) -> None:
    """A full page comes back while visible flows remain, with their total."""
    visible = {str(flow.id) for flow in account_flows if flow.name.startswith("shown")}
    assert all(isinstance(flow.id, UUID) for flow in account_flows)

    first = client.get(path, params={**params, "skip": 0, "limit": 2})
    assert first.status_code == 200, first.text
    assert first.headers["X-Total-Count"] == "3"
    assert len(first.json()) == 2

    second = client.get(path, params={**params, "skip": 2, "limit": 2})
    assert second.status_code == 200, second.text
    assert second.headers["X-Total-Count"] == "3"
    ids = [row["id"] for row in first.json() + second.json()]
    assert len(ids) == 3
    assert set(ids) == visible


@pytest.mark.parametrize(
    "path,params",
    [
        ("/api/v1/flows", {}),
        ("/api/v1/flows/summary", {}),
        ("/api/v1/flows/lookup", {"purpose": "ci"}),
        ("/api/v1/flows/lookup", {"purpose": "chat"}),
        ("/api/v1/flows/lookup", {"purpose": "select"}),
    ],
)
def test_flow_lists_without_authorizer_page_in_sql(
    client: TestClient,
    account_flows: list[models.Flow],
    path: str,
    params: dict[str, str],
) -> None:
    """With nothing hidden, SQL paging and the SQL count agree."""
    pages = [
        client.get(path, params={**params, "skip": skip, "limit": 4}) for skip in (0, 4)
    ]
    assert all(page.status_code == 200 for page in pages)
    assert {page.headers["X-Total-Count"] for page in pages} == {"6"}
    assert [len(page.json()) for page in pages] == [4, 2]
    ids = {row["id"] for page in pages for row in page.json()}
    assert ids == {str(flow.id) for flow in account_flows}


def test_flow_choice_scopes() -> None:
    """Only account-local eligible bindings cross the selector boundary."""
    from types import SimpleNamespace
    from uuid import uuid4

    from preloop.api.endpoints.flows import _flow_choice

    owner = uuid4()
    config = {"enabled": True, "repositories": [{"project_id": "a"}]}
    flow = SimpleNamespace(
        id=uuid4(),
        account_id=owner,
        name="Review",
        publication_mode=None,
        chat_alias="review",
        source_preset_id=uuid4(),
        runner_pool="server",
        is_enabled=True,
        trigger_project_ids=["a"],
        git_clone_config=config,
        agent_type="codex",
        allowed_mcp_tools=[],
        allowed_mcp_servers=[],
        agent_config={"host_exec_profile": "local"},
    )

    def choices() -> list[str] | None:
        """Return the matching project ids."""
        return _flow_choice(flow, "ci", owner).ci_project_ids

    assert choices() == ["a"]
    assert _flow_choice(flow, "ci", uuid4()).ci_project_ids is None
    chat = _flow_choice(flow, "chat", owner)
    assert chat.chat_alias == "review"
    assert chat.source_preset_id == flow.source_preset_id
    assert set(chat.model_dump(exclude_none=True)) == {
        "id",
        "name",
        "chat_alias",
        "source_preset_id",
    }
    flow.is_enabled = False
    assert choices() is None
    assert _flow_choice(flow, "chat", owner).chat_alias is None
    flow.is_enabled = True
    flow.trigger_project_ids = ["b"]
    assert choices() is None
    flow.trigger_project_ids = ["a", "b"]
    config["repositories"] = [{"project_id": "a"}, {"project_id": "b"}]
    assert choices() is None
    flow.publication_mode = "read_only"
    config.update(publication_mode="read_only", ci_project_selection=True)
    assert choices() == ["a", "b"]
    assert _flow_choice(flow, "ci", owner).shared
    assert _flow_choice(flow, "chat", owner).chat_alias is None
    flow.runner_pool = "local"
    assert choices() == ["a", "b"]
    flow.agent_config = {"agent_config": flow.agent_config}
    assert choices() == ["a", "b"]
    for field, invalid in [
        ("agent_type", "openhands"),
        ("runner_pool", "auto"),
        ("allowed_mcp_tools", ["tool"]),
        ("allowed_mcp_servers", ["server"]),
        ("agent_config", {}),
        ("agent_config", {"host_exec_profile": "local", "workspace": "dir"}),
        (
            "agent_config",
            {"host_exec_profile": "local", "execution_path": "persistent"},
        ),
        ("agent_config", {"host_exec_profile": "local", "harness": True}),
    ]:
        original = getattr(flow, field)
        setattr(flow, field, invalid)
        assert choices() is None
        setattr(flow, field, original)
    config["repositories"] = [{"project_id": "a"}, {"project_id": "a"}]
    assert choices() is None


def test_summary_filter_and_count_use_all_visible_rows(
    client: TestClient, account_flows: list[models.Flow], hide_odd_flows: None
) -> None:
    """Search and sort precede the page boundary and cannot reveal denied rows."""
    path = "/api/v1/flows/summary"
    for query, names in [
        ("hidden", []),
        ("flow-4", ["shown-flow-4"]),
        ("PuSh", ["shown-flow-4", "shown-flow-2", "shown-flow-0"]),
        ("custom flow", ["shown-flow-4", "shown-flow-2", "shown-flow-0"]),
    ]:
        params = {"search": query, "sort": "-flow", "type": "custom"}
        count = client.get(path, params={**params, "limit": 0})
        assert count.status_code == 200, count.text
        assert count.json() == []
        assert count.headers["X-Total-Count"] == str(len(names))
        for skip, name in enumerate(names):
            page = client.get(path, params={**params, "skip": skip, "limit": 1})
            assert page.headers["X-Total-Count"] == str(len(names))
            assert [row["name"] for row in page.json()] == [name]
    assert client.get(path, params={"sort": "unknown"}).status_code == 422


def test_summary_range_sort_status_and_type(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Rank the full list by measured values, with the same window as the cells."""

    def create(name: str, **fields: Any) -> models.Flow:
        """Create a flow in the test account."""
        return crud.crud_flow.create(
            db_session,
            flow_in=FlowCreate(
                name=name, prompt_template="Check the result", agent_config={}, **fields
            ),
            account_id=test_user.account_id,
        )

    preset = create("Review template", is_preset=True, is_enabled=False)
    create("Blank")
    busy = create("Review", source_preset_id=preset.id, trigger_event_source="webhook")
    run = crud.crud_flow_execution.create(
        db_session,
        FlowExecutionCreate.model_validate({"flow_id": busy.id, "status": "FAILED"}),
    )
    crud.crud_api_usage.log_gateway_request(
        db_session,
        endpoint="/v1/responses",
        method="POST",
        status_code=200,
        duration=0.1,
        user_id=str(test_user.id),
        account_id=str(test_user.account_id),
        flow_id=str(busy.id),
        flow_execution_id=str(run.id),
        model_alias="example",
        provider_name="example",
        prompt_tokens=4,
        completion_tokens=2,
        total_tokens=6,
        estimated_cost=0.05,
    )
    now = datetime.now(UTC)
    past = (now - timedelta(days=1)).isoformat()
    future = (now + timedelta(days=1)).isoformat()
    path = "/api/v1/flows/summary"
    for key in ("runs", "failed", "tokens", "cost", "last_run"):
        page = client.get(
            path,
            params={
                "limit": 1,
                "stats_since": past,
                "include_stats": "true",
                "sort": "-" + key,
            },
        )
        assert page.status_code == 200, page.text
        (row,) = page.json()
        assert row["name"] == "Review"
        stats = row["execution_stats"]
        assert stats["failed"] == stats["runs"] == 1
        assert stats["token_usage"]["total_tokens"] == 6
        assert stats["cost"] == 0.05
    cases: list[tuple[dict[str, Any], list[str]]] = [
        ({"status": "failing", "stats_since": past}, ["Review"]),
        ({"status": "failing", "stats_since": future}, []),
        ({"status": "paused"}, ["Review template"]),
        ({"status": ["draft", "paused"], "sort": "flow"}, ["Blank", "Review template"]),
        ({"status": "enabled", "search": "template"}, ["Review"]),
        ({"type": str(preset.id)}, ["Review"]),
        ({"type": "custom", "sort": ["status", "-flow"]}, ["Blank", "Review template"]),
        ({"sort": ["trigger", "flow"]}, ["Blank", "Review template", "Review"]),
        ({"search": "%"}, []),
    ]
    for filters, expected in cases:
        page = client.get(path, params={**filters, "limit": 50})
        count = client.get(path, params={**filters, "limit": 0})
        assert page.status_code == count.status_code == 200
        assert count.headers["X-Total-Count"] == str(len(expected))
        assert [row["name"] for row in page.json()] == expected
        assert not count.json()


@pytest.mark.parametrize("hidden", [False, True])
def test_summary_catalogue_filters_leave_retired_flows_out(
    client: TestClient,
    db_session: Session,
    account_flows: list[models.Flow],
    hidden: bool,
) -> None:
    """Search, sort and status keep retired flows out unless asked for.

    The retirement predicate and the catalogue filters both apply, in the SQL
    path and in the authorizer path, and the count agrees with the rows.
    """
    retired = account_flows[0]
    crud.crud_flow.set_lifecycle(db_session, flow=retired, retired=True)
    authorizer = account_hooks.get_authorizer()
    if hidden:
        account_hooks.register_authorizer(
            lambda ctx, action, resource: None  # visible, but per-row path
        )
    try:
        path = "/api/v1/flows/summary"
        params: dict[str, Any] = {"search": "flow", "sort": "flow", "limit": 50}
        default = client.get(path, params=params)
        assert default.status_code == 200, default.text
        names = [row["name"] for row in default.json()]
        assert retired.name not in names
        assert default.headers["X-Total-Count"] == "5" == str(len(names))
        assert names == sorted(names)

        count = client.get(path, params={**params, "limit": 0})
        assert count.headers["X-Total-Count"] == "5"

        paused = client.get(path, params={**params, "status": "paused"})
        assert [row["name"] for row in paused.json()] == []
        assert paused.headers["X-Total-Count"] == "0"

        everything = client.get(path, params={**params, "include_retired": "true"})
        rows = {row["name"]: row for row in everything.json()}
        assert everything.headers["X-Total-Count"] == "6"
        assert rows[retired.name]["retired_at"] is not None
        # A retired flow is also paused, but its state reads Retired.
        retired_paused = client.get(
            path, params={**params, "include_retired": "true", "status": "paused"}
        )
        assert [row["name"] for row in retired_paused.json()] == []
        retired_only = client.get(path, params={**params, "status": "retired"})
        assert [row["name"] for row in retired_only.json()] == [retired.name]
    finally:
        account_hooks.register_authorizer(authorizer)


def test_summary_retired_status_lists_only_retired_flows(
    client: TestClient, db_session: Session, account_flows: list[models.Flow]
) -> None:
    """The retired status is the "Retired" scope: those flows and their count."""
    retired = account_flows[:2]
    for flow in retired:
        crud.crud_flow.set_lifecycle(db_session, flow=flow, retired=True)
    path = "/api/v1/flows/summary"
    page = client.get(path, params={"status": "retired", "sort": "flow"})
    assert page.status_code == 200, page.text
    assert sorted(row["name"] for row in page.json()) == sorted(
        flow.name for flow in retired
    )
    assert page.headers["X-Total-Count"] == "2"
    count = client.get(path, params={"status": "retired", "limit": 0})
    assert count.headers["X-Total-Count"] == "2"
    paused = client.get(path, params={"status": "paused"})
    assert paused.headers["X-Total-Count"] == "0"
    mixed = client.get(path, params={"status": ["retired", "enabled"]})
    assert mixed.headers["X-Total-Count"] == "6"


def test_find_flow_by_name(
    client: TestClient, account_flows: list[models.Flow]
) -> None:
    """Apply name search before the page limit and treat patterns literally."""
    path = "/api/v1/flows/summary"
    page = client.get(path, params={"q": "SHOWN-flow-4", "limit": 1})
    assert page.headers["X-Total-Count"] == "1"
    assert [row["id"] for row in page.json()] == [str(account_flows[4].id)]
    assert client.get(path, params={"q": "%"}).json() == []


def test_find_flow_respects_authorizer(
    client: TestClient, account_flows: list[models.Flow], hide_odd_flows: None
) -> None:
    """Hidden names cannot be enumerated through results or their totals."""
    page = client.get("/api/v1/flows/summary", params={"q": "hidden"})
    assert page.headers["X-Total-Count"] == "0"
    assert page.json() == []


@pytest.mark.parametrize("restricted", [False, True])
def test_summary_name_and_catalogue_share_page_and_count(
    client: TestClient,
    account_flows: list[models.Flow],
    restricted: bool,
    request: pytest.FixtureRequest,
) -> None:
    """Intersect name, catalogue and visibility before counting and paging."""
    if restricted:
        request.getfixturevalue("hide_odd_flows")
    path = "/api/v1/flows/summary"
    params = {"q": " SHOWN ", "search": "push", "type": "custom", "sort": "-flow"}
    for query, expected in [
        (params, ["shown-flow-4", "shown-flow-2", "shown-flow-0"]),
        ({**params, "search": "flow-2"}, ["shown-flow-2"]),
        (
            {**params, "q": "hidden"},
            [] if restricted else ["hidden-flow-5", "hidden-flow-3", "hidden-flow-1"],
        ),
        ({**params, "q": "%"}, []),
    ]:
        count = client.get(path, params={**query, "limit": 0})
        assert count.status_code == 200
        assert count.json() == []
        assert count.headers["X-Total-Count"] == str(len(expected))
        for skip in range(len(expected) + 1):
            page = client.get(path, params={**query, "skip": skip, "limit": 1})
            assert page.headers["X-Total-Count"] == str(len(expected))
            assert [row["name"] for row in page.json()] == expected[skip : skip + 1]

"""Synthetic controller checkout, private comparisons and private receipts."""

import asyncio
import base64
import hashlib
import json
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy.orm import Session

from preloop.models import crud, models
from preloop.models.crud.base import CRUDBase
from preloop.schemas.ci_execution import EventReviewBinding
from preloop.services import event_review, publication_credentials
from preloop.services.read_only_review import public_startup_receipt
from preloop.services.review_context import ContextSnapshot, resolve_context
from preloop.services.review_context_checkout import prepare_context
from preloop.services.review_context_evidence import RECEIPT_KEY, ContextEvidence
from preloop.services.review_context_grants import (
    ContextAudience,
    approve_context,
    authorize_context_execution,
    preview_context,
    revoke_context,
)
from preloop.services.review_context_sources import PreparedSource
from preloop.services.review_diff import compute_diff
from preloop.services.review_finalization import evaluate_review_document
from tests.services.test_event_review_posting import account_owner  # noqa: F401
from tests.services.test_event_review_posting import github_app_signing  # noqa: F401
from tests.services.test_event_review_posting import quiet_dispatch  # noqa: F401
from tests.services.test_event_review_posting import (
    OTHER,
    _document,
    _event,
    arm,
    deliver,
    finish,
    post,
    publish_github,
    world_for,
)
from tests.services.test_platform_review import RESULT
from tests.services.test_review_context import git, source_commit
from tests.services.test_review_context_fetch import local_upload

pytestmark = pytest.mark.usefixtures("quiet_dispatch")


@pytest.mark.asyncio
async def test_context_snapshot_requires_live_account_local_git_app_projects(
    db_session: Session,
    test_user: Any,
    test_viewer_user: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world = world_for(db_session, test_user)
    arm(monkeypatch, world)
    execution = (await deliver(world, _event(world, world.projects[0])))[0]
    primary = EventReviewBinding.model_validate(execution.ci_review_binding)
    assert resolve_context(db_session, primary) is None
    local = world_for(db_session, test_user)
    foreign = world_for(db_session, test_viewer_user)

    def set_source(project: models.Project) -> None:
        config = deepcopy(world.flow.git_clone_config)
        config["ci_project_selection"] = False
        config["repositories"][0]["context_repositories"] = [
            {
                "project_id": str(project.id),
                "commit": OTHER,
                "kind": "gitlink",
                "path": "lib",
            }
        ]
        world.flow.git_clone_config = config
        db_session.flush()

    authority = crud.crud_ci_administration.require_review_context_admin
    authority(db_session, actor=test_user, account_id=primary.account_id)
    with pytest.raises(PermissionError, match="administration denied"):
        authority(db_session, actor=test_user, account_id=foreign.account.id)
    with monkeypatch.context() as machine:
        machine.setattr(
            test_user,
            "_auth_api_key",
            SimpleNamespace(requires_machine_authorization=True),
            raising=False,
        )
        with pytest.raises(PermissionError, match="CI credentials"):
            authority(db_session, actor=test_user, account_id=primary.account_id)

    set_source(foreign.projects[0])
    with pytest.raises(ValueError, match="project unavailable"):
        resolve_context(db_session, primary)
    project = local.projects[0]
    set_source(project)
    snapshot = resolve_context(db_session, primary)
    assert snapshot is not None
    assert snapshot.primary == primary
    assert snapshot.revision == world.flow.config_revision
    assert snapshot.sources[0].repository_identifier == project.identifier
    assert snapshot.sources[0].installation_id == str(local.installation_id)
    with pytest.raises(ValueError, match="same-repository"):
        resolve_context(
            db_session, primary.model_copy(update={"fork_label_event_id": "1"})
        )
    with pytest.raises(ValueError, match="same-repository"):
        resolve_context(
            db_session,
            primary.model_copy(
                update={
                    "source": "operator_recovery",
                    "recovery_requested_by": test_user.id,
                }
            ),
        )
    with pytest.raises(ValueError, match="Primary repository identity changed"):
        resolve_context(
            db_session, primary.model_copy(update={"repository_identifier": "919191"})
        )
    for change in (
        {"ci_project_selection": True},
        {"setup_commands": ["echo setup"]},
        {"review_integrity": {"require_inspection": False}},
    ):
        prior = world.flow.git_clone_config
        world.flow.git_clone_config = {**prior, **change}
        db_session.flush()
        with pytest.raises(ValueError, match="dedicated hosted"):
            resolve_context(db_session, primary)
        world.flow.git_clone_config = prior
        db_session.flush()
    world.tracker.url = "https://example.com"
    db_session.flush()
    with pytest.raises(ValueError, match="identity unavailable"):
        resolve_context(db_session, primary)
    world.tracker.url = primary.tracker_url
    local.tracker.auth_type = "pat"
    db_session.flush()
    with pytest.raises(ValueError, match="GitHub App"):
        resolve_context(db_session, primary)
    local.tracker.auth_type = "github_app"
    project.identifier = primary.repository_identifier
    db_session.flush()
    with pytest.raises(ValueError, match="Duplicate dependency"):
        resolve_context(db_session, primary)
    project.identifier = "919191"
    db_session.flush()
    assert resolve_context(db_session, primary) != snapshot
    local.installation.suspended_at = datetime.now(timezone.utc)
    db_session.flush()
    with pytest.raises(ValueError, match="identity unavailable"):
        resolve_context(db_session, primary)
    local.organization.is_active = False
    db_session.flush()
    with pytest.raises(ValueError, match="project unavailable"):
        resolve_context(db_session, primary)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure",
    [
        None,
        "missing_pin",
        "base_changed",
        "fetch",
        "revoke",
        "changed",
        "revoked_admin",
        "revoked_grant",
        "cancelled",
        "timeout",
        "publish_moved",
        "publish_revoked",
    ],
)
async def test_context_staging_is_all_or_nothing(
    db_session: Session,
    test_user: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    failure: str | None,
) -> None:
    monkeypatch.setenv("PRELOOP_INSTANCE_ID", "test-install")
    primary = tmp_path / "primary"
    staging = tmp_path / "staging"
    primary.mkdir()
    staging.mkdir()
    world = world_for(db_session, test_user)
    broker = arm(monkeypatch, world)
    primary_project = world.projects[0]
    dependencies = world_for(db_session, test_user, projects=4)
    _allow_organization(db_session, world)
    _allow_organization(db_session, dependencies)
    _, audience = _review_model(db_session, world)
    config = deepcopy(world.flow.git_clone_config)
    pins = []
    objects = {}
    files = {}
    for index, project in enumerate(dependencies.projects):
        root = tmp_path / f"source{index}"
        root.mkdir()
        body = f"lib{index}".encode() * (2000 if index == 3 else 1)
        commit = source_commit(root, {"lib.txt": ("100644", body)})
        git(root, "update-ref", "refs/heads/main", commit)
        objects[commit] = root
        path = f"lib{index}.lock" if index else "lib0"
        pins.append(
            {
                "project_id": str(project.id),
                "path": path,
                "kind": "sha1_file" if index else "gitlink",
                "commit": commit,
                "files": ["lib.txt"],
            }
        )
        if index == 0:
            files[path] = ("160000", commit.encode())
        elif failure != "missing_pin" or index != 3:
            files[path] = ("100644", f"{commit}\n".encode())
    config["ci_project_selection"] = False
    base = source_commit(primary, {"a": ("100644", b"before")})
    source_commit(primary, files)
    head = git(
        primary, "commit-tree", git(primary, "write-tree"), "-p", base, "-m", "head"
    )
    git(primary, "update-ref", "HEAD", head)
    broker.add(str(primary_project.identifier), 7, _document(primary_project, sha=head))
    event = _event(world, primary_project, sha=head)
    preview = await event_review.build_event_review_binding(
        db_session, world.flow, {**event, "project_id": str(primary_project.id)}
    )
    assert preview.binding is not None
    world.flow.git_clone_config = config
    db_session.flush()
    snapshot = preview_context(
        db_session,
        actor=test_user,
        primary=preview.binding,
        pins=pins,
        audience=audience,
    )
    assert resolve_context(db_session, preview.binding) is None
    monkeypatch.setattr(event_review, "CONTEXT_RUNTIME_AVAILABLE", True)
    grant_id = approve_context(
        db_session, actor=test_user, expected=snapshot, audience=audience
    )
    assert world.flow.config_revision == snapshot.revision + 1
    (execution,) = await deliver(world, event)
    execution.status = "RUNNING"
    diff = compute_diff(str(primary), base, head)["diff"]
    diff["base_sha"] = execution.ci_review_binding["base_sha"]
    execution.startup_receipt = {
        "commit": head,
        "checkout_verified": True,
        "setup_completed": True,
        "diff": diff,
    }
    db_session.flush()
    approved = authorize_context_execution(
        db_session, execution_id=execution.id, account_id=world.account.id
    )
    assert approved.primary.context_grant_id == grant_id
    if failure == "base_changed":
        broker.add(
            str(primary_project.identifier),
            7,
            _document(primary_project, sha=head, base=OTHER),
        )
    calls: list[str] = []

    async def provider(request: httpx.Request) -> httpx.Response:
        if request.method == "DELETE":
            calls.append(f"revoke-{request.headers['Authorization'][-1]}")
            return httpx.Response(503 if failure == "revoke" else 204)
        index = len(calls) // 3
        if request.method == "GET":
            commit = pins[index - 1]["commit"]
            root = objects[commit]
            tree = git(root, "rev-parse", f"{commit}^{{tree}}")
            blob = git(root, "rev-parse", f"{commit}:lib.txt")
            data = git(root, "cat-file", "blob", blob).encode()
            if "/commits/" in request.url.path:
                await fetch(request, index)
            objects_by_id = {
                commit: {"tree": {"sha": tree}},
                tree: {
                    "truncated": False,
                    "tree": [
                        {
                            "path": "lib.txt",
                            "type": "blob",
                            "mode": "100644",
                            "sha": blob,
                        }
                    ],
                },
                blob: {
                    "encoding": "base64",
                    "size": len(data),
                    "content": base64.b64encode(data).decode(),
                },
            }
            oid = request.url.path.split("/")[-1]
            return httpx.Response(200, json={"sha": oid, **objects_by_id[oid]})
        assert request.method == "POST"
        project = primary_project if index == 0 else dependencies.projects[index - 1]
        if request.url.host == "github.com":
            assert request.url.path == f"/{project.slug}.git/git-upload-pack"
            auth = base64.b64encode(
                f"x-access-token:synthetic-{index}".encode()
            ).decode()
            assert request.headers["Authorization"] == f"Basic {auth}"
            return await fetch(request, index)
        assert json.loads(request.content) == {
            "repository_ids": [int(project.identifier)],
            "permissions": {"contents": "read"},
        }
        calls.append(f"mint-{index}")
        return httpx.Response(
            201,
            json={
                "token": f"synthetic-{index}",
                "expires_at": "2099-01-01T00:00:00Z",
                "repositories": [
                    {"id": int(project.identifier), "full_name": project.slug}
                ],
                "permissions": {"contents": "read"},
            },
        )

    async def fetch(request: httpx.Request, index: int) -> httpx.Response:
        calls.append(f"fetch-{index}")
        commit = head if index == 0 else pins[index - 1]["commit"]
        if not index:
            assert f"want {commit}\n".encode() in request.content
        if failure == "cancelled":
            raise asyncio.CancelledError
        if failure == "timeout":
            await asyncio.sleep(0)
        if index == 1 and failure == "revoked_grant":
            revoke_context(db_session, actor=test_user, grant_id=grant_id)
        if index == 1 and failure == "revoked_admin":
            world.account.primary_user_id = None
            db_session.flush()
        if index == 2 and failure == "fetch":
            raise ValueError(f"fetch failed for synthetic-{index}")
        if index == 4 and failure == "changed":
            world.flow.prompt_template = "Updated after admission"
            db_session.flush()
        return httpx.Response(200) if index else local_upload(request, primary, wants=2)

    if failure == "timeout":
        monkeypatch.setattr(
            "preloop.services.review_context_checkout.FETCH_TIMEOUT_SECONDS", 0
        )
    monkeypatch.setattr(
        publication_credentials.jwt, "encode", lambda *_a, **_kw: "synthetic"
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(provider)) as client:

        async def stage() -> tuple[bytes, tuple[PreparedSource, ...]]:
            return await prepare_context(
                db_session,
                execution_id=execution.id,
                approved=approved,
                staging_parent=staging,
                verified_diff=diff,
                client=client,
            )

        if failure in {None, "publish_moved", "publish_revoked"}:
            patch, result = await stage()
            assert [source.commit for source in result] == list(objects)
            await _assert_source_evidence(
                db_session,
                execution,
                approved,
                result,
                patch=patch,
                failure=failure,
                world=world,
                monkeypatch=monkeypatch,
            )
        elif failure == "cancelled":
            with pytest.raises(asyncio.CancelledError):
                await stage()
        elif failure == "base_changed":
            with pytest.raises(PermissionError, match="candidate changed"):
                await stage()
        elif failure in {"changed", "revoked_grant"}:
            with pytest.raises(PermissionError, match="grant"):
                await stage()
        elif failure == "revoked_admin":
            with pytest.raises(PermissionError, match="administration denied"):
                await stage()
        else:
            assert failure is not None
            with pytest.raises(
                ValueError,
                match={
                    "missing_pin": "pin missing",
                    "timeout": "fetch timed out",
                    "fetch": "fetch failed",
                    "revoke": "revocation failed",
                }[failure],
            ) as refused:
                await stage()
            assert "synthetic-" not in str(refused.value)
    assert list(staging.iterdir()) == []
    count = {
        "base_changed": 0,
        "missing_pin": 1,
        "revoke": 1,
        "revoked_admin": 2,
        "revoked_grant": 2,
        "fetch": 3,
        "cancelled": 1,
        "timeout": 1,
    }.get(failure or "", 5)
    assert calls == [
        f"{action}-{i}" for i in range(count) for action in ("mint", "fetch", "revoke")
    ]


async def _assert_source_evidence(
    db: Session,
    execution: models.FlowExecution,
    approved: ContextSnapshot,
    prepared: tuple[PreparedSource, ...],
    *,
    patch: bytes,
    failure: str | None,
    world: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A primary receipt or clipped read cannot cover the four required sources."""

    execution_id = UUID(str(execution.id))
    if prepared:
        evidence = ContextEvidence(execution_id, approved, prepared)
        with pytest.raises(ValueError, match="Incomplete"):
            evidence.persist(db)
        content = evidence.comparison_input(patch, prepared)
        assert [
            item["files"]["lib.txt"] for item in json.loads(content)["dependencies"]
        ] == ["lib0", "lib1", "lib2", "lib3" * 2000]
        comparison = {
            "input_sha256": hashlib.sha256(content.encode()).hexdigest(),
            "outcomes": ["compatible"] * 4,
        }
        with pytest.raises(ValueError, match="input changed"):
            evidence.acknowledge_comparison(b"changed", prepared, comparison)
        evidence.acknowledge_comparison(patch, prepared, comparison)
        assert approved.primary.context_grant_id
        crud.crud_review_context_grant.claim_comparison(
            db, execution_id=execution_id, grant_id=approved.primary.context_grant_id
        )
        with pytest.raises(PermissionError, match="already requested"):
            crud.crud_review_context_grant.claim_comparison(
                db,
                execution_id=execution_id,
                grant_id=approved.primary.context_grant_id,
            )
        evidence.persist(db)
    refreshed = crud.crud_flow_execution.get(
        db, id=execution_id, account_id=str(approved.primary.account_id), refresh=True
    )
    assert refreshed is execution and isinstance(execution.startup_receipt, dict)
    saved_receipt = execution.startup_receipt[RECEIPT_KEY]
    if prepared:
        evidence.require_inspection(saved_receipt)
    assert [row["verified_reads"] for row in saved_receipt["sources"]] == [1, 1, 1, 1]
    assert saved_receipt["grant_id"] == str(approved.primary.context_grant_id)
    flow = execution.flow

    def outcome(*, diff_reads: int = 1) -> dict[str, Any]:
        checked = evaluate_review_document(
            flow,
            {**RESULT, "head_sha": approved.primary.head_sha},
            binding=execution.ci_review_binding,
            diff=None,
            inspection={"diff_commands": diff_reads},
            execution=execution,
            db=db,
            require_head=True,
        )
        assert checked["validation"]["valid"] is True
        return checked["integrity"]

    assert outcome()["status"] == "verified"
    assert "no_repository_inspection" in outcome(diff_reads=0)["reasons"]
    assert RECEIPT_KEY not in (public_startup_receipt(execution) or {})
    assert "lib.txt" not in repr(saved_receipt) and "synthetic-" not in repr(
        saved_receipt
    )
    if prepared:
        with pytest.raises(ValueError, match="authority changed"):
            evidence.persist(db)
    tampered = deepcopy(saved_receipt)
    tampered["sources"][0]["manifest_sha256"] = "0" * 64
    for invalid in (None, tampered, {**saved_receipt, "execution_id": str(uuid4())}):
        if prepared:
            with pytest.raises(ValueError, match="receipt"):
                evidence.require_inspection(invalid)

    execution.status = "FAILED"
    db.flush()
    assert outcome()["status"] == "verified"
    for broken in (None, tampered, {**saved_receipt, "execution_id": str(uuid4())}):
        execution.startup_receipt = {**execution.startup_receipt, RECEIPT_KEY: broken}
        db.flush()
        assert "review_context_unavailable" in outcome()["reasons"]
    execution.startup_receipt = {
        **execution.startup_receipt,
        RECEIPT_KEY: saved_receipt,
    }
    db.flush()
    assert outcome()["status"] == "verified"
    finished = finish(
        world, execution, result={**RESULT, "head_sha": approved.primary.head_sha}
    )
    github = publish_github(world, monkeypatch)
    github.add_pull(
        approved.primary.repository_slug,
        approved.primary.repository_identifier,
        head=approved.primary.head_sha,
    )
    if failure in {"publish_moved", "publish_revoked"}:
        original = event_review.read_pull_request_for_event
        checks = 0

        async def change_after_plan(*args: Any, **kwargs: Any) -> Any:
            nonlocal checks
            checks += 1
            pull = await original(*args, **kwargs)
            if failure == "publish_moved":
                return {**pull, "base": {**pull["base"], "sha": OTHER}}
            if checks == 2:
                grant_id = approved.primary.context_grant_id
                assert grant_id is not None
                revoke_context(db, actor=world.user, grant_id=grant_id)
            return pull

        monkeypatch.setattr(
            event_review, "read_pull_request_for_event", change_after_plan
        )
        await post(world, finished)
        assert checks == (1 if failure == "publish_moved" else 2)
        assert not github.reviews and not github.statuses
        if failure == "publish_moved":
            assert not github.mints
        else:
            assert len(github.mints) == len(github.revoked) == 1
        return

    published = await post(world, finished)
    assert published is not None and published["review"] == "posted", published
    assert list(github.reviews) == [(approved.primary.repository_slug, 7)]
    assert all(
        source.repository_slug not in str(github.calls) for source in approved.sources
    )
    flow.prompt_template = "Changed after capture"
    db.flush()
    assert "review_context_unavailable" in outcome()["reasons"]


def _review_model(
    db: Session, world: SimpleNamespace
) -> tuple[models.AIModel, ContextAudience]:
    model = crud.crud_ai_model.create_with_account(
        db,
        account_id=world.account.id,
        obj_in={
            "api_key": "synthetic-key",
            "name": "review",
            "provider_name": "openai",
            "model_identifier": "synthetic",
        },
    )
    audience = ContextAudience(
        model_id=model.id,
        model_identifier="synthetic",
        provider="openai",
        result="primary_pull_request_and_account",
        artifacts="none",
        logs="metadata_only",
    )

    world.flow.ai_model_id = model.id
    return model, audience


def _allow_organization(db: Session, world: SimpleNamespace) -> None:
    CRUDBase(models.TrackerScopeRule).create(
        db,
        obj_in={
            "tracker_id": world.tracker.id,
            "scope_type": "ORGANIZATION",
            "rule_type": "INCLUDE",
            "identifier": world.organization.identifier,
        },
    )


@pytest.mark.asyncio
async def test_context_grant_bound_to_admitted_event(
    db_session: Session,
    test_user: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db = db_session
    world = world_for(db, test_user)
    dependency = world_for(db, test_user)
    arm(monkeypatch, world)
    project = world.projects[0]
    preview = await event_review.build_event_review_binding(
        db, world.flow, {**_event(world, project), "project_id": str(project.id)}
    )
    primary = preview.binding
    assert primary is not None
    model, audience = _review_model(db, world)
    config = deepcopy(world.flow.git_clone_config)
    config["ci_project_selection"] = False
    pins = [
        {
            "project_id": str(dependency.projects[0].id),
            "files": ["lib.txt"],
            "commit": OTHER,
            "kind": "gitlink",
            "path": "lib",
        }
    ]
    world.flow.git_clone_config = config
    db.flush()

    def preview_pins() -> ContextSnapshot:
        return preview_context(
            db, actor=test_user, primary=primary, pins=pins, audience=audience
        )

    with pytest.raises(PermissionError, match="scope"):
        preview_pins()
    _allow_organization(db, world)
    _allow_organization(db, dependency)
    snapshot = preview_pins()

    def approve() -> UUID:
        return approve_context(
            db, actor=test_user, expected=snapshot, audience=audience
        )

    with pytest.raises(PermissionError, match="unavailable"):
        approve()
    assert resolve_context(db, primary) is None
    monkeypatch.setattr(event_review, "CONTEXT_RUNTIME_AVAILABLE", True)
    grant_id = approve()
    with pytest.raises(PermissionError, match="changed"):
        approve()
    with monkeypatch.context() as disabled:
        disabled.setattr(event_review, "CONTEXT_RUNTIME_AVAILABLE", False)
        assert await deliver(world, _event(world, project)) == []
    rows = await deliver(world, _event(world, project))
    (run,) = rows
    assert run.ci_review_binding["context_grant_id"] == str(grant_id)

    def check() -> ContextSnapshot:
        return authorize_context_execution(
            db, execution_id=run.id, account_id=world.account.id
        )

    admitted = check()
    assert admitted.sources == snapshot.sources
    assert admitted.primary.delivery_id != primary.delivery_id
    with pytest.raises(PermissionError):
        authorize_context_execution(
            db, execution_id=uuid4(), account_id=world.account.id
        )
    from preloop.models.crud.ci_execution import CiAction
    from preloop.services.ci_execution import ensure_ci_dispatch_admission
    from preloop.services.read_only_review import prepare_read_only_review

    # Exercise the actual dispatch gates, not just the grant resolver.
    await ensure_ci_dispatch_admission(db, execution=run)
    await event_review.ensure_event_review_admission(db, execution=run)
    context: dict[str, Any] = {}
    await prepare_read_only_review(db, world.flow, run, context, mint=False)
    (repo,) = context["git_clone_config"]["repositories"]
    assert repo["commit"] == primary.head_sha
    assert "context_repositories" not in repo
    assert OTHER not in repr(context)
    with pytest.raises(PermissionError, match="Pinned review context unavailable"):
        crud.crud_ci_execution.authorize_dispatch(
            db, execution=run, action=CiAction.PUBLISH_REVIEW
        )
    model.api_endpoint = "https://example.com"
    db.flush()
    with pytest.raises(PermissionError, match="audience"):
        check()
    model.api_endpoint = None
    db.flush()
    assert check() == admitted
    revoke_context(db, actor=test_user, grant_id=grant_id)
    with pytest.raises(PermissionError, match="grant"):
        check()
    denied = await event_review.build_event_review_binding(
        db, world.flow, {**_event(world, project), "project_id": str(project.id)}
    )
    assert denied.skip_reason == "review_context_denied"
    snapshot = preview_pins()
    assert approve() != grant_id
    with pytest.raises(PermissionError, match="grant"):
        check()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "outcome",
    [
        "compatible",
        "incomplete",
        "incompatible",
        "refusal",
        "wrong_blob",
        "truncated",
        "symlink",
    ],
)
async def test_selected_file_review(
    outcome: str,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Approve a draft, admit its ready event, verify real Git and compare exact files."""
    from preloop.services.review_context_admin import (
        ReviewContextApproval,
        ReviewContextProposal,
        administer,
    )
    from preloop.services.review_context_evidence import verified_context
    from preloop.services.review_context_runtime import check_context
    from tests.services.test_platform_review import inspect

    db = db_session
    monkeypatch.setenv("PRELOOP_INSTANCE_ID", "test-install")
    monkeypatch.setattr(event_review, "CONTEXT_RUNTIME_AVAILABLE", True)
    world = world_for(db, test_user)
    deps = world_for(db, test_user)
    _allow_organization(db, world)
    _allow_organization(db, deps)
    broker = arm(monkeypatch, world)
    project = world.projects[0]
    dep = deps.projects[0]
    flow = world.flow
    model = crud.crud_ai_model.create_with_account(
        db,
        obj_in={
            "name": "Test",
            "provider_name": "openai",
            "model_identifier": "synthetic",
            "api_key": "synthetic-key",
        },
        account_id=test_user.account_id,
    )
    flow.ai_model_id = model.id
    flow.git_clone_config = {**flow.git_clone_config, "ci_project_selection": False}
    db.flush()
    base = source_commit(tmp_path, {"a": ("100644", b"before")})
    git(tmp_path, "update-index", "--add", "--cacheinfo", f"160000,{OTHER},lib")
    head = git(
        tmp_path, "commit-tree", git(tmp_path, "write-tree"), "-p", base, "-m", "head"
    )
    git(tmp_path, "update-ref", "HEAD", head)
    broker.add(
        str(project.identifier), 7, _document(project, sha=head, base=base, draft=True)
    )
    proposal = ReviewContextProposal.model_validate(
        {
            "flow_id": flow.id,
            "head_sha": head,
            "pr_number": 7,
            "action": "ready_for_review",
            "sources": [
                {
                    "project_id": dep.id,
                    "kind": "gitlink",
                    "path": "lib",
                    "commit": OTHER,
                    "files": ["lib.h"],
                }
            ],
            "audience": {
                "model_id": model.id,
                "model_identifier": "synthetic",
                "provider": "openai",
                "result": "primary_pull_request_and_account",
                "artifacts": "none",
                "logs": "metadata_only",
            },
        }
    )
    preview = await administer(db, test_user, proposal)
    approval = ReviewContextApproval(
        **proposal.model_dump(),
        preview_sha256=preview["preview_sha256"],
        authorize_one_paid_comparison_per_execution=True,
    )
    with pytest.raises(PermissionError):
        await administer(
            db, test_user, approval.model_copy(update={"preview_sha256": "a" * 64})
        )
    from preloop.models.schemas.flow import FlowResponse
    from preloop.services.review_context_admin import context_status

    grant = await administer(db, test_user, approval)
    assert context_status(db, test_user, flow.id)["grant_id"] == grant["grant_id"]
    assert "lib.h" not in repr(
        FlowResponse.model_validate(flow, from_attributes=True).git_clone_config
    )
    with pytest.raises(PermissionError):
        context_status(db, test_user, flow.id, clear_revision=flow.config_revision)
    broker.add(str(project.identifier), 7, _document(project, sha=head, base=base))
    (execution,) = await deliver(
        world,
        _event(
            world,
            project,
            sha=head,
            action="ready_for_review",
            event_type="pull_request_ready_for_review",
        ),
    )
    assert execution.ci_review_binding["context_grant_id"] == grant["grant_id"]
    execution.status = "RUNNING"
    execution.startup_receipt = {
        "commit": head,
        "checkout_verified": True,
        "setup_completed": True,
        **compute_diff(str(tmp_path), base, head),
    }
    db.flush()
    result = {**RESULT, "head_sha": head}
    assert await check_context(db, flow, execution, result) == "primary_unverified"
    inspect(db, execution)
    calls = []
    body = b"private-header\n" * 500
    blob = hashlib.sha1(
        f"blob {len(body)}\0".encode() + body, usedforsecurity=False
    ).hexdigest()
    tree = "d" * 40

    def provider(request: httpx.Request) -> httpx.Response:
        if request.method == "DELETE":
            calls.append("revoked")
            return httpx.Response(204)
        if request.url.path.endswith("/pulls/7"):
            return httpx.Response(200, json=_document(project, sha=head, base=base))
        if request.url.host == "api.openai.com":
            assert calls == ["revoked", "revoked"]
            calls.append("compared")
            req = json.loads(request.content)
            assert req["store"] is False
            data = json.loads(req["input"])
            assert data["dependencies"][0]["files"]["lib.h"] == body.decode()
            assert OTHER in data["patch"]
            return httpx.Response(
                200,
                json={
                    "status": "completed",
                    "usage": {"input_tokens": 1250, "output_tokens": 10},
                    "output": [
                        {
                            "type": "message",
                            "status": "completed",
                            "content": [
                                {
                                    "type": "output_text",
                                    "text": json.dumps({"outcomes": [outcome]}),
                                }
                            ],
                        }
                    ],
                },
            )
        if request.url.host == "github.com":
            return local_upload(request, tmp_path, wants=2)
        if request.method == "POST":
            repo = project if not calls else dep
            assert json.loads(request.content)["repository_ids"] == [
                int(repo.identifier)
            ]
            return httpx.Response(
                201,
                json={
                    "token": "synthetic-token",
                    "expires_at": "2099-01-01T00:00:00Z",
                    "repositories": [
                        {"id": int(repo.identifier), "full_name": repo.slug}
                    ],
                    "permissions": {"contents": "read"},
                },
            )
        objects = {
            f"commits/{OTHER}": {"sha": OTHER, "tree": {"sha": tree}},
            f"trees/{tree}": {
                "sha": tree,
                "truncated": outcome == "truncated",
                "tree": [
                    {
                        "path": "lib.h",
                        "type": "blob",
                        "mode": "120000" if outcome == "symlink" else "100644",
                        "sha": blob,
                    }
                ],
            },
            f"blobs/{blob}": {
                "sha": blob,
                "encoding": "base64",
                "size": len(body),
                "content": base64.b64encode(
                    body[::-1] if outcome == "wrong_blob" else body
                ).decode(),
            },
        }
        return httpx.Response(200, json=objects[request.url.path.split("/git/")[1]])

    client = httpx.AsyncClient
    with monkeypatch.context() as m:
        m.setattr(publication_credentials.jwt, "encode", lambda *_a, **_kw: "synthetic")
        m.setattr(
            httpx,
            "AsyncClient",
            lambda **kw: client(transport=httpx.MockTransport(provider), **kw),
        )
        if outcome in {"refusal", "wrong_blob", "truncated", "symlink"}:
            with pytest.raises(ValueError):
                await check_context(db, flow, execution, result)
            assert calls == ["revoked", "revoked"] + (
                ["compared"] if outcome == "refusal" else []
            )
            assert not verified_context(
                db, flow, execution, execution.ci_review_binding
            )
            return
        assert await check_context(db, flow, execution, result) == outcome
    assert calls == ["revoked", "revoked", "compared"]
    assert verified_context(db, flow, execution, execution.ci_review_binding) is (
        outcome == "compatible"
    )
    from preloop.services.review_context_evidence import context_outcome

    assert context_outcome(db, flow, execution, execution.ci_review_binding) == outcome
    assert "private-header" not in repr(execution.startup_receipt)
    assert RECEIPT_KEY not in (public_startup_receipt(execution) or {})
    revoke_context(db, actor=test_user, grant_id=UUID(grant["grant_id"]))
    assert not verified_context(db, flow, execution, execution.ci_review_binding)
    flow.is_enabled = False
    db.flush()
    context_status(db, test_user, flow.id, clear_revision=flow.config_revision)
    assert "context_repositories" not in flow.git_clone_config["repositories"][0]

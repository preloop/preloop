"""Concurrent submission and human decision locks on reciprocal flows."""

from concurrent.futures import ThreadPoolExecutor
from queue import Queue
from time import monotonic, sleep

from sqlalchemy import Engine, text
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import crud_account, crud_flow


def test_reciprocal_proposal_waits_for_lower_flow_first(db_engine: Engine) -> None:
    """A decision holding the low ID can finish while a reverse proposal waits."""
    with Session(db_engine) as seed:
        account = crud_account.create(
            seed, obj_in={"organization_name": "Example review"}, commit=False
        )
        flows = [
            models.Flow(
                account_id=account.id,
                name=name,
                prompt_template="Report",
                agent_config={},
            )
            for name in ("Review", "Report")
        ]
        seed.add_all(flows)
        seed.flush()
        low, high = sorted(f.id for f in flows)
        account_id = account.id
        seed.commit()
    waiting: Queue[int] = Queue()

    def propose() -> None:
        with Session(db_engine) as session:
            session.execute(text("SET LOCAL lock_timeout = '10s'"))
            waiting.put(session.scalar(text("SELECT pg_backend_pid()")))
            crud_flow.lock_review_pair(
                session, account_id=account_id, caller_id=high, target_id=low
            )

    try:
        with ThreadPoolExecutor(max_workers=1) as pool, Session(db_engine) as decision:
            decision.execute(text("SET LOCAL lock_timeout = '2s'"))
            crud_flow.get(decision, id=low, account_id=account_id, for_update=True)
            future = pool.submit(propose)
            pid = waiting.get(timeout=5)
            deadline = monotonic() + 5
            while not decision.scalar(
                text("SELECT pg_backend_pid() = ANY(pg_blocking_pids(:pid))"),
                {"pid": pid},
            ):
                assert monotonic() < deadline, "Proposal did not wait for the lower ID"
                sleep(0.01)
            crud_flow.get(decision, id=high, account_id=account_id, for_update=True)
            decision.commit()
            future.result(timeout=5)
    finally:
        with Session(db_engine) as cleanup:
            for flow_id in (low, high):
                cleanup.delete(cleanup.get(models.Flow, flow_id))
            cleanup.flush()
            cleanup.delete(cleanup.get(models.Account, account_id))
            cleanup.commit()


def test_same_digest_submission_overlaps_acceptance(db_engine: Engine) -> None:
    """Acceptance waits on the flows while a retry validates the same document."""
    from datetime import UTC, datetime, timedelta
    from uuid import uuid4
    from sqlalchemy import select
    from preloop.api.endpoints.flow_reviews import Decision, decide_proposal
    from preloop.models.crud import (
        crud_role,
        crud_user,
        crud_user_role,
        flow_change_proposal,
    )
    from preloop.schemas.flow_change import ProposeFlowChange
    from preloop.services.flow_definition_tools import _propose

    with Session(db_engine, expire_on_commit=False) as db:
        account = crud_account.create(
            db, obj_in={"organization_name": "Example review"}, commit=False
        )
        user = crud_user.create(
            db,
            obj_in={
                "account_id": account.id,
                "username": uuid4().hex,
                "email": f"{uuid4().hex}@example.com",
                "hashed_password": "unused",
                "is_active": True,
            },
            commit=False,
        )
        owner = crud_role.get_by_name(db, name="owner")
        assert owner is not None
        crud_user_role.create(
            db, obj_in={"user_id": user.id, "role_id": owner.id}, commit=False
        )
        target = models.Flow(
            account_id=account.id,
            name="Report",
            prompt_template="Report",
            agent_config={},
        )
        caller = models.Flow(
            account_id=account.id,
            name="Review",
            prompt_template="Assess",
            agent_config={},
            review_grant={"mode": "account"},
            allowed_mcp_tools=[{"name": "propose_flow_change"}],
        )
        db.add_all([target, caller])
        db.flush()
        run = models.FlowExecution(flow_id=caller.id, status="RUNNING")
        db.add_all(
            [
                run,
                models.FlowExecution(
                    flow_id=target.id,
                    status="SUCCEEDED",
                    start_time=datetime.now(UTC) - timedelta(days=1),
                ),
            ]
        )
        db.flush()
        request = ProposeFlowChange(
            flow_id=target.id,
            base_revision=target.config_revision,
            changes={"timeout_seconds": 600},
            reason="Allow collection time",
            evidence={"metric": "runs"},
            expected_outcome="Finish collection",
            evaluation_window_days=7,
        )
        digest = _propose(
            db=db,
            current_user=user,
            flow=target,
            caller=caller,
            request=request,
            execution_id=run.id,
            project_id=None,
            end=datetime.now(UTC),
        )["digest"]
        uid, aid, cid, tid, eid = user.id, account.id, caller.id, target.id, run.id
    waiting: Queue[int] = Queue()

    def accept() -> str:
        with Session(db_engine) as session:
            session.execute(text("SET LOCAL lock_timeout = '10s'"))
            waiting.put(session.scalar(text("SELECT pg_backend_pid()")))
            actor = session.get(models.User, uid)
            return decide_proposal(
                digest,
                Decision(decision="accept", note="Trial the timeout."),
                session,
                actor,
            )["status"]

    try:
        with ThreadPoolExecutor(max_workers=1) as pool, Session(db_engine) as retry:
            crud_flow.lock_review_pair(
                retry, account_id=aid, caller_id=cid, target_id=tid
            )
            future = pool.submit(accept)
            pid = waiting.get(timeout=5)
            deadline = monotonic() + 5
            while not retry.scalar(
                text("SELECT pg_backend_pid() = ANY(pg_blocking_pids(:pid))"),
                {"pid": pid},
            ):
                assert monotonic() < deadline
                sleep(0.01)
            row = retry.scalars(
                select(models.FlowChangeProposal)
                .where(models.FlowChangeProposal.digest == digest)
                .with_for_update(nowait=True)
            ).one()
            assert flow_change_proposal.store_proposal(
                retry,
                account_id=aid,
                project_id=None,
                flow_id=tid,
                digest=digest,
                document=row.document,
                proposer_flow_id=cid,
                proposer_execution_id=eid,
            )
            assert future.result(timeout=5) == "applied"
    finally:
        with Session(db_engine) as cleanup:
            cleanup.delete(cleanup.get(models.Account, aid))
            cleanup.commit()

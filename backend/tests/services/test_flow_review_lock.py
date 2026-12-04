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

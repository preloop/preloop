"""Coordinate cold image pulls and retire labelled Docker agent containers."""

import asyncio
import json
import logging
import os
import time
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import NAMESPACE_URL, UUID, uuid5

import aiodocker
from aiodocker.exceptions import DockerError
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from preloop.agents.log_lines import StampedLines, line_time, log_line_id, map_line
from preloop.models import models
from preloop.models.crud import crud_flow, crud_flow_execution, crud_flow_execution_log
from preloop.models.crud.flow_execution import ARTIFACT_TRANSFER_FAILURES
from preloop.models.crud.flow_execution_log import docker_log_id
from preloop.models.db.session import get_session_factory
from preloop.services.upstream_identity import instance_id
from preloop.utils.reporting_window import as_utc
from preloop.utils.secret_scrubbing import scrub_secrets

logger = logging.getLogger(__name__)
EXECUTION_LABEL = "preloop.execution_id"
FLOW_LABEL = "preloop.flow_id"
AGENT_LABEL = "preloop.agent_type"
INSTANCE_LABEL = "preloop.instance_id"


NO_DOCKER_MESSAGE = (
    "This server cannot start agents: it has no access to Docker. Connect a "
    "private runner to run flows, for example with `preloop runner setup` on "
    "this machine, then run the flow again."
)


class DockerUnavailableError(RuntimeError):
    """This process has no Docker daemon to talk to."""


def open_docker_client() -> aiodocker.Docker:
    """Connect to the Docker daemon of this machine.

    Returns:
        A client the caller must close.

    Raises:
        DockerUnavailableError: When no Docker host is configured and no socket
            exists, which is the normal state of a Docker Compose install.
    """
    try:
        return aiodocker.Docker()
    except AssertionError as exc:
        # aiodocker only asserts that it found a host.
        raise DockerUnavailableError(NO_DOCKER_MESSAGE) from exc


def image_pull_timeout() -> int:
    """Return the configured pull deadline in seconds, with zero disabling it."""
    limit = int(os.getenv("AGENT_IMAGE_PULL_TIMEOUT_SECONDS", "0"))
    if limit < 0:
        raise ValueError("AGENT_IMAGE_PULL_TIMEOUT_SECONDS must be nonnegative")
    return limit


async def ensure_agent_image(
    docker: aiodocker.Docker,
    image: str,
    progress: Callable[[int], Awaitable[None]] | None,
) -> None:
    """Pull a missing image once per daemon, reporting elapsed time to each waiter."""

    async def present() -> bool:
        try:
            await docker.images.inspect(image)
        except DockerError as exc:
            if exc.status == 404:
                return False
            raise
        return True

    if await present():
        return

    started = time.monotonic()

    async def report() -> None:
        elapsed = int(time.monotonic() - started)
        logger.info("Pulling agent image (%ss elapsed)", elapsed)
        if progress:
            await progress(elapsed)

    async def report_elapsed() -> None:
        while True:
            await asyncio.sleep(30)
            await report()

    await report()
    limit = image_pull_timeout()
    reporter = asyncio.create_task(report_elapsed())
    try:
        async with asyncio.timeout(limit or None) as timer:
            daemon = (await docker.system.info())["ID"]
            key = uuid5(NAMESPACE_URL, f"preloop:agent-image:{daemon}:{image}")
            with get_session_factory()() as db:
                previous = crud_flow_execution.image_pull_failure(db, key=key)
                while True:
                    with crud_flow_execution.runtime_lease(
                        db, key=f"agent-image:{key}"
                    ) as acquired:
                        if acquired:
                            if await present():
                                return
                            failed = crud_flow_execution.image_pull_failure(db, key=key)
                            if failed and failed != previous:
                                raise RuntimeError(failed[1])
                            try:
                                async for event in docker.images.pull(
                                    image, stream=True
                                ):
                                    if event.get("error"):
                                        raise DockerError(500, event["error"])
                            except (DockerError, TimeoutError) as exc:
                                detail = (
                                    exc.message
                                    if isinstance(exc, DockerError)
                                    else "Docker connection timed out"
                                )
                                reason = (
                                    scrub_secrets(
                                        f"Pulling agent image failed: {detail}"
                                    )
                                    or "Pulling agent image failed"
                                )
                                crud_flow_execution.finish_image_pull(
                                    db, key=key, failure=reason
                                )
                                raise RuntimeError(reason) from exc
                            except asyncio.CancelledError:
                                if timer.expired():
                                    crud_flow_execution.finish_image_pull(
                                        db,
                                        key=key,
                                        failure=f"Pulling agent image exceeded {limit}s",
                                    )
                                raise
                            if previous:
                                crud_flow_execution.finish_image_pull(
                                    db, key=key, failure=None
                                )
                            return
                    await asyncio.sleep(1)
    except TimeoutError as exc:
        reason = (
            f"Pulling agent image exceeded {limit}s"
            if timer.expired()
            else "Pulling agent image failed: Docker connection timed out"
        )
        raise RuntimeError(reason) from exc
    except DockerError as exc:
        raise RuntimeError(f"Pulling agent image failed: {exc.message}") from exc
    finally:
        reporter.cancel()
        await asyncio.gather(reporter, return_exceptions=True)


async def _store_terminal_logs(container: Any, db: Session, execution_id: str) -> None:
    """Fill gaps in the live transcript before its Docker log source is removed."""
    batch: list[tuple[str, dict]] = []
    ordinal = 0
    # A run streamed before lines had ids of their own is stored by number.
    numbered = crud_flow_execution_log.get(
        db, id=UUID(docker_log_id(execution_id, container.id, 1))
    )
    stamped = StampedLines()
    async for frame in container.log(
        stdout=True, stderr=True, follow=True, timestamps=True
    ):
        line = map_line(
            stamped.read(
                frame.decode("utf-8", errors="replace")
                if isinstance(frame, bytes)
                else frame
            ),
            str.rstrip,
        )
        if not line:
            continue
        ordinal += 1
        log_id = None if numbered else log_line_id(execution_id, line)
        batch.append(
            (
                execution_id,
                {
                    "type": "agent_log_line",
                    **({"log_id": log_id, **line_time(line)} if log_id else {}),
                    "_persistence_id": log_id
                    or docker_log_id(execution_id, container.id, ordinal),
                    "payload": {
                        "line": line,
                        "docker_container_id": container.id,
                        "docker_log_ordinal": ordinal,
                    },
                },
            )
        )
        if len(batch) == 100:
            crud_flow_execution_log.append_logs(db, batch)
            batch.clear()
    crud_flow_execution_log.append_logs(db, batch)


async def remove_finished_containers(
    docker: aiodocker.Docker,
    *,
    execution_id: str | None = None,
    db: Session,
) -> None:
    """Remove captured agents for a completed run, or sweep eligible runtimes.

    The targeted caller has stored its successful result. A periodic sweep
    checks committed status and retention, and requires installation ownership
    before deleting a container whose execution row has disappeared.
    """
    required = [FLOW_LABEL, AGENT_LABEL, EXECUTION_LABEL]
    if execution_id:
        required[-1] += f"={execution_id}"
    candidates = await docker.containers.list(
        all=1, filters=json.dumps({"label": required})
    )
    for container in candidates:
        try:
            info = await container.show()
            labels = info["Config"].get("Labels") or {}
            owner = labels.get(EXECUTION_LABEL)
            if not owner or not labels.get(FLOW_LABEL) or not labels.get(AGENT_LABEL):
                continue
            if execution_id is not None:
                if owner == execution_id and info["State"]["Status"] in {
                    "exited",
                    "dead",
                }:
                    await _store_terminal_logs(container, db, owner)
                    await container.delete(v=True)
                continue
            try:
                row_id = UUID(owner)
            except ValueError:
                continue
            with crud_flow_execution.runtime_lease(
                db, key=f"flow-run:{row_id}"
            ) as acquired:
                if not acquired:
                    continue
                lifecycle = crud_flow_execution.container_lifetime(
                    db, execution_id=row_id
                )
                if lifecycle is None:
                    # Older agents have no installation label. Their row can
                    # still prove ownership on a shared daemon when it exists.
                    installation = labels.get(INSTANCE_LABEL)
                    if installation:
                        if installation != instance_id():
                            continue
                    else:
                        try:
                            legacy_flow_id = UUID(labels[FLOW_LABEL])
                        except ValueError:
                            continue
                        if crud_flow.get(db, id=legacy_flow_id) is None:
                            continue
                else:
                    flow_id, status, ended, artifact_failure = lifecycle
                    if str(flow_id) != labels[FLOW_LABEL]:
                        continue
                    if status not in crud_flow_execution.TERMINAL_EXECUTION_STATUSES:
                        continue
                    if status in {"FAILED", "TIMEOUT", "TIMED_OUT"}:
                        retention = int(
                            os.getenv(
                                "AGENT_FAILED_CONTAINER_RETENTION_SECONDS", "86400"
                            )
                        )
                        if ended is None or as_utc(ended) + timedelta(
                            seconds=retention
                        ) > datetime.now(timezone.utc):
                            continue
                    elif artifact_failure:
                        # The source may contain the only copy of a successful
                        # run's artifacts. An operator can recover it in place.
                        continue
                    if info["State"]["Status"] not in {"dead", "exited", "created"}:
                        await container.stop()
                    await _store_terminal_logs(container, db, owner)
                await container.delete(force=True, v=True)
        except SQLAlchemyError as exc:
            db.rollback()
            logger.warning(
                "Retaining agent after storage failure: %s", type(exc).__name__
            )
        except DockerError as exc:
            if exc.status != 404:
                logger.warning("Agent container cleanup failed (Docker %s)", exc.status)


async def sweep_docker_agents(db: Session) -> None:
    """Sweep this worker's Docker daemon once per periodic maintenance pass."""
    from preloop.agents.kubernetes import detect_kubernetes_environment

    if detect_kubernetes_environment():
        return
    try:
        client = open_docker_client()
    except DockerUnavailableError:
        # Nothing was started here, so there is nothing to sweep.
        return
    async with client as docker:
        await remove_finished_containers(docker, db=db)


async def retire_successful_agent(execution: models.FlowExecution | None) -> None:
    """Retire Docker sessions after the successful terminal result was stored."""
    name = getattr(execution, "runtime_launch_name", None)
    if (
        execution is None
        or not isinstance(name, str)
        or execution.status != "SUCCEEDED"
        or not name.startswith("docker:")
    ):
        return
    from preloop.services.review_completion_evidence import completion_facts

    if (
        set(completion_facts(execution).get("post_result_failures") or [])
        & ARTIFACT_TRANSFER_FAILURES
    ):
        return
    try:
        with get_session_factory()() as db:
            async with aiodocker.Docker() as docker:
                await remove_finished_containers(
                    docker, execution_id=str(execution.id), db=db
                )
    except Exception as exc:
        logger.warning(
            "Deferring agent container removal to the sweep: %s", type(exc).__name__
        )

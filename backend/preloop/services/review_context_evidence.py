"""Private per-execution source receipts and bounded, verified reviewer reads."""

from __future__ import annotations

import hashlib
import json
from typing import Any
from uuid import UUID

from sqlalchemy.orm import Session

from preloop.models import crud, models
from preloop.schemas.ci_execution import EventReviewBinding
from preloop.services.review_context import (
    RECEIPT_KEY,
    ContextSnapshot,
)
from preloop.services.review_context_grants import authorize_context_execution
from preloop.services.review_context_sources import PreparedSource


def _digest(primary: EventReviewBinding, receipt: dict[str, Any]) -> str:
    """Bind the entire signed-event identity, including delivery, to the receipt."""
    record = [primary.model_dump(mode="json"), receipt]
    return hashlib.sha256(
        json.dumps(record, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def verified_context(
    db: Session | None, flow: Any, execution: Any, binding: Any
) -> bool:
    """Only compatibility verified by the controller permits publication."""
    return context_outcome(db, flow, execution, binding) == "compatible"


def context_outcome(db: Session | None, flow: Any, execution: Any, binding: Any) -> str:
    """Reauthorize and match a private controller record. Never rebuild missing reads."""
    from preloop.services.event_review import CONTEXT_RUNTIME_AVAILABLE

    if (
        not CONTEXT_RUNTIME_AVAILABLE
        or db is None
        or not isinstance(execution, models.FlowExecution)
    ):
        return "unavailable"
    try:
        primary = EventReviewBinding.model_validate(binding)
        if (
            primary.context_grant_id is None
            or primary.flow_id != flow.id
            or primary.account_id != flow.account_id
        ):
            return "unavailable"
        approved = authorize_context_execution(
            db,
            execution_id=UUID(str(execution.id)),
            account_id=primary.account_id,
            phase="verification",
        )
        startup = execution.startup_receipt
        if (
            approved.primary != primary
            or approved.revision != flow.config_revision
            or not isinstance(startup, dict)
            or startup.get("commit") != primary.head_sha
            or startup.get("checkout_verified") is not True
        ):
            return "unavailable"
        receipt = startup.get(RECEIPT_KEY)
        if not isinstance(receipt, dict):
            return "unavailable"
        from preloop.services.review_diff import review_diff_identity

        diff = review_diff_identity(execution)
        check = receipt.get("comparison")
        if (
            not diff
            or not isinstance(check, dict)
            or check.get("patch_sha256") != diff["sha256"]
            or not isinstance(check.get("outcomes"), list)
            or len(check["outcomes"]) != len(approved.sources)
            or any(
                item not in ("compatible", "incompatible", "incomplete")
                for item in check["outcomes"]
            )
        ):
            return "unavailable"
        sources = receipt.get("sources")
        if (
            not isinstance(sources, list)
            or len(sources) != len(approved.sources)
            or any(
                not isinstance(row, dict)
                or type(row.get("verified_reads")) is not int
                or not source.pin.files
                or row["verified_reads"] != len(source.pin.files)
                for row, source in zip(sources, approved.sources, strict=True)
            )
        ):
            return "unavailable"
        if not crud.crud_review_context_grant.verifies_receipt(
            db,
            execution_id=UUID(str(execution.id)),
            grant_id=primary.context_grant_id,
            digest=_digest(primary, receipt),
        ):
            return "unavailable"
        if "incompatible" in check["outcomes"]:
            return "incompatible"
        if "incomplete" in check["outcomes"]:
            return "incomplete"
        return "compatible"
    except (ValueError, PermissionError):
        return "unavailable"


class ContextEvidence:
    """Collect live controller observations independently of the primary diff.

    Only the isolated reader delivers verified bytes through the private
    model channel. Never replay stored logs, gateway messages, model claims
    or previously stored counts.
    """

    def __init__(
        self,
        execution_id: UUID,
        approved: ContextSnapshot,
        sources: tuple[PreparedSource, ...],
    ) -> None:
        self.execution_id = execution_id
        self.approved = approved
        self._comparison: dict[str, Any] = {}
        self._metadata: list[dict[str, Any]] = []
        if not sources or len(sources) != len(approved.sources):
            raise ValueError("Missing required dependency source")
        for grant, prepared in zip(approved.sources, sources, strict=True):
            if (
                grant.pin.commit != prepared.commit
                or not grant.pin.files
                or sorted(prepared.files) != list(grant.pin.files)
            ):
                raise ValueError("Selected dependency changed")
            self._metadata.append(
                {
                    **grant.pin.model_dump(mode="json", exclude={"files"}),
                    "repository_identifier": grant.repository_identifier,
                    "tracker_id": str(grant.tracker_id),
                    "installation_id": grant.installation_id,
                    "tree": prepared.tree,
                    "manifest_sha256": prepared.manifest_sha256,
                    "file_count": len(prepared.files),
                    "byte_count": sum(map(len, prepared.files.values())),
                    "checkout": "verified",
                }
            )

    def reauthorize(self, db: Session) -> None:
        """Check the execution and the original approval before each exposure."""
        if (
            authorize_context_execution(
                db,
                execution_id=self.execution_id,
                account_id=self.approved.primary.account_id,
                phase="live",
            )
            != self.approved
        ):
            raise PermissionError("Dependency read authorization changed")

    def comparison_input(
        self, patch: bytes, sources: tuple[PreparedSource, ...]
    ) -> str:
        """Serialize exact UTF-8 bytes from the immutable selected file ranges."""
        dependencies = []
        for index, (grant, src) in enumerate(
            zip(self.approved.sources, sources, strict=True)
        ):
            if src.manifest_sha256 != self._metadata[index]["manifest_sha256"]:
                raise ValueError("Selected source changed")
            files = {path: src.files[path].decode() for path in grant.pin.files}
            dependencies.append({"pin": grant.pin.path, "files": files})
        return json.dumps(
            {"patch": patch.decode(), "dependencies": dependencies}, ensure_ascii=False
        )

    def acknowledge_comparison(
        self,
        patch: bytes,
        sources: tuple[PreparedSource, ...],
        comparison: dict[str, Any],
    ) -> None:
        """Count whole files only on acknowledgement of the exact request."""
        if (
            hashlib.sha256(self.comparison_input(patch, sources).encode()).hexdigest()
            != comparison["input_sha256"]
        ):
            raise ValueError("Comparison input changed")
        self._comparison = {
            **comparison,
            "patch_sha256": hashlib.sha256(patch).hexdigest(),
        }

    def receipt(self) -> dict[str, Any]:
        """Emit only bounded metadata, never file contents, commands or credentials."""
        primary = self.approved.primary
        return {
            "version": 1,
            **({"comparison": self._comparison} if self._comparison else {}),
            "execution_id": str(self.execution_id),
            "grant_id": str(primary.context_grant_id),
            "project_id": str(primary.project_id),
            "head_sha": primary.head_sha,
            "flow_revision": self.approved.revision,
            "sources": [
                {
                    **metadata,
                    "verified_reads": metadata["file_count"] if self._comparison else 0,
                }
                for metadata in self._metadata
            ],
        }

    def persist(self, db: Session) -> None:
        """Write once during a live run. Never backfill evidence after completion."""
        if not self._comparison:
            raise ValueError("Incomplete dependency comparison")
        primary = self.approved.primary
        execution = crud.crud_flow_execution.lock_for_runner_completion(
            db, execution_id=self.execution_id, account_id=primary.account_id
        )
        if (
            execution is None
            or primary.context_grant_id is None
            or execution.status not in crud.crud_flow_execution.LIVE_LAUNCH_STATUSES
            or execution.flow_id != primary.flow_id
            or execution.flow_revision != self.approved.revision
            or EventReviewBinding.model_validate(execution.ci_review_binding) != primary
            or RECEIPT_KEY in (execution.startup_receipt or {})
            or not isinstance(execution.startup_receipt, dict)
            or execution.startup_receipt.get("commit") != primary.head_sha
            or execution.startup_receipt.get("checkout_verified") is not True
            or authorize_context_execution(
                db,
                execution_id=self.execution_id,
                account_id=primary.account_id,
                phase="live",
            )
            != self.approved
        ):
            raise ValueError("Dependency receipt unavailable or authority changed")
        receipt = self.receipt()
        crud.crud_review_context_grant.record_receipt(
            db,
            execution_id=self.execution_id,
            grant_id=primary.context_grant_id,
            digest=_digest(primary, receipt),
        )
        crud.crud_flow_execution.record_startup_receipt(
            db, execution_id=self.execution_id, receipt={RECEIPT_KEY: receipt}
        )

    def require_inspection(self, stored: Any) -> None:
        """Compare persisted metadata to this controller's independent observations."""
        if json.dumps(stored, sort_keys=True) != json.dumps(
            self.receipt(), sort_keys=True
        ):
            raise ValueError("Missing or changed dependency receipt")
        if not self._comparison:
            raise ValueError("Required dependency inspection incomplete")

"""Policy change tools share the management dispatcher and its authority checks."""

from typing import Annotated, Any
from uuid import UUID

from fastmcp import Context
from pydantic import Field

from preloop.schemas.management_tools import RuleOperation
from preloop.services.dynamic_fastmcp import DynamicFastMCP
from preloop.services.management_tools import _read


def register_policy_tools(mcp: DynamicFastMCP) -> None:
    """Expose submission, replay and caller-scoped status. No decision tools."""

    @mcp.tool()
    async def propose_policy_change(
        yaml: str | None = None,
        operations: list[RuleOperation] | None = None,
        ctx: Context | None = None,
    ) -> Any:
        """Submit YAML or rule operations for human review. Never applies a change."""
        return await _read(
            "propose_policy_change",
            {
                "yaml": yaml,
                "operations": [op.model_dump(exclude_none=True) for op in operations]
                if operations is not None
                else None,
            },
            ctx,
        )

    @mcp.tool()
    async def simulate_policy(
        yaml: str | None = None,
        operations: list[RuleOperation] | None = None,
        proposal_id: UUID | None = None,
        limit: Annotated[int, Field(ge=1, le=100)] = 50,
        ctx: Context | None = None,
    ) -> Any:
        """Replay recent calls against current policy, a draft or your proposal."""
        return await _read(
            "simulate_policy",
            {
                "yaml": yaml,
                "operations": [op.model_dump(exclude_none=True) for op in operations]
                if operations is not None
                else None,
                "proposal_id": str(proposal_id) if proposal_id else None,
                "limit": limit,
            },
            ctx,
        )

    @mcp.tool()
    async def get_policy_proposal(proposal_id: UUID, ctx: Context | None = None) -> Any:
        """Read one of your policy proposals."""
        return await _read(
            "get_policy_proposal", {"proposal_id": str(proposal_id)}, ctx
        )

    @mcp.tool()
    async def list_policy_proposals(
        offset: Annotated[int, Field(ge=0)] = 0,
        limit: Annotated[int, Field(ge=1, le=100)] = 50,
        ctx: Context | None = None,
    ) -> Any:
        """List your proposals, newest first."""
        return await _read(
            "list_policy_proposals", {"offset": offset, "limit": limit}, ctx
        )

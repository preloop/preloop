"""Deposit only the fixed synthetic trial images from the coordinator session."""

import asyncio
import base64
import hashlib
import json
import os
from pathlib import Path
from uuid import UUID

from fastmcp import Client


async def upload(client: Client, root: Path) -> list[str]:
    """Map trial filenames to neutral variant names and verify stored hashes."""
    ids = []
    for label, variant in (("A", "silent"), ("B", "clear")):
        for width in (390, 1280):
            for state in ("direct-sent", "retry-failed", "retry-sent"):
                path = root / f"{variant}-{width}-{state}.png"
                if path.is_symlink() or path.stat().st_size > 1024 * 1024:
                    raise ValueError("Expected an inline screenshot from the trial")
                data = path.read_bytes()
                result = await client.call_tool(
                    "deposit_artifact",
                    {
                        "name": f"{label}-{width}-{state}.png",
                        "kind": "screenshot",
                        "content": {
                            "type": "image",
                            "mimeType": "image/png",
                            "data": base64.b64encode(data).decode("ascii"),
                        },
                    },
                )
                descriptor = result.structured_content
                if (
                    not descriptor
                    or descriptor["sha256"] != hashlib.sha256(data).hexdigest()
                ):
                    raise ValueError("Missing or mismatched screenshot")
                ids.append(str(UUID(descriptor["id"])))
    if len(set(ids)) != len(ids):
        raise ValueError("Incomplete screenshot set")
    return ids


async def main() -> None:
    """Use only the session-bound token supplied by the coordinator runtime."""
    async with Client(
        os.environ["PRELOOP_MCP_URL"], auth=os.environ["PRELOOP_API_TOKEN"]
    ) as client:
        print(
            json.dumps({"shared_artifact_ids": await upload(client, Path("evidence"))})
        )


if __name__ == "__main__":
    asyncio.run(main())

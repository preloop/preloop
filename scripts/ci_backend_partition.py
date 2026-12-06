"""Assign collected nodes of exceptionally long backend files to one shard."""

import json
import os
from pathlib import Path

import pytest


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(
    config: pytest.Config, items: list[pytest.Item]
) -> None:
    """Keep full files and assign unseen nodes to their file's first shard."""
    assignment = json.loads(os.environ["PRELOOP_CI_PARTITION"])
    shards = json.loads(Path(assignment["plan"]).read_text())["shards"]
    group = assignment["group"]
    first: dict[str, int] = {}
    owners: dict[str, int] = {}
    for index, shard in enumerate(shards, 1):
        for path, nodes in shard["nodes"].items():
            first.setdefault(path, index)
            owners.update(dict.fromkeys(nodes, index))

    kept = []
    other_shards = []
    for item in items:
        path = item.nodeid.split("::", 1)[0]
        if owners.get(item.nodeid, first.get(path, group)) == group:
            kept.append(item)
        else:
            other_shards.append(item)
    if other_shards:
        config.hook.pytest_deselected(items=other_shards)
        items[:] = kept

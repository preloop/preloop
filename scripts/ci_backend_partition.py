"""Assign collected nodes of exceptionally long backend files to one shard."""

from collections import defaultdict
from itertools import cycle
import json
import os
from pathlib import Path

import pytest


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(
    config: pytest.Config, items: list[pytest.Item]
) -> None:
    """Keep full files and distribute unseen nodes across their file's slices."""
    assignment = json.loads(os.environ["PRELOOP_CI_PARTITION"])
    shards = json.loads(Path(assignment["plan"]).read_text())["shards"]
    group = assignment["group"]
    destinations: dict[str, list[int]] = defaultdict(list)
    owners: dict[str, int] = {}
    for index, shard in enumerate(shards, 1):
        for path, slices in shard["nodes"].items():
            for nodes in slices:
                destinations[path].append(index)
                owners.update(dict.fromkeys(nodes, index))

    unseen = {path: cycle(groups) for path, groups in destinations.items()}
    kept = []
    other_shards = []
    for item in items:
        path = item.nodeid.split("::", 1)[0]
        owner = owners.get(item.nodeid)
        if owner is None:
            owner = next(unseen[path]) if path in unseen else group
        if owner == group:
            kept.append(item)
        else:
            other_shards.append(item)
    if other_shards:
        config.hook.pytest_deselected(items=other_shards)
        items[:] = kept

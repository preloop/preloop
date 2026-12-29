"""Read policy YAML written by people.

PyYAML follows YAML 1.1, where a bare ``on`` is the boolean true. The
sensitive-data rule key is called ``on``, so ``on: [tool.args]`` used to load
as ``{True: [...]}`` and fail with "Field required". :func:`load_policy_yaml`
reads that one key as text. Every other scalar, including ``on``, ``off``,
``yes`` and ``no`` as values or as keys elsewhere, loads as ``yaml.safe_load``
loads it.

Every reader of a policy document must use this function, not
``yaml.safe_load``.
"""

from __future__ import annotations

from typing import IO, Any, Iterator

import yaml

_BOOL_TAG = "tag:yaml.org,2002:bool"
_MERGE_TAG = "tag:yaml.org,2002:merge"
_STR_TAG = "tag:yaml.org,2002:str"


def _mappings(node: yaml.Node, seen: set[int]) -> Iterator[yaml.MappingNode]:
    """Yield a mapping node and the mappings merged into it with ``<<``."""
    if id(node) in seen:
        return
    seen.add(id(node))
    if isinstance(node, yaml.SequenceNode):
        for item in node.value:
            yield from _mappings(item, seen)
    elif isinstance(node, yaml.MappingNode):
        yield node
        for key, value in node.value:
            if key.tag == _MERGE_TAG:
                yield from _mappings(value, seen)


def _values(node: yaml.Node, name: str) -> Iterator[yaml.Node]:
    """Yield the values stored under the key ``name`` of a mapping node."""
    for mapping in _mappings(node, set()):
        for key, value in mapping.value:
            if isinstance(key, yaml.ScalarNode) and key.value == name:
                yield value


def _name_rule_targets(root: yaml.Node) -> None:
    """Turn a bare ``on`` key of every sensitive-data rule into text."""
    if not isinstance(root, yaml.MappingNode):
        return
    for block in _values(root, "sensitive_data"):
        for rules in _values(block, "rules"):
            if not isinstance(rules, yaml.SequenceNode):
                continue
            for rule in rules.value:
                if not isinstance(rule, yaml.MappingNode):
                    continue
                for mapping in _mappings(rule, set()):
                    for key, _value in mapping.value:
                        if key.tag == _BOOL_TAG and key.value.lower() == "on":
                            key.tag, key.value = _STR_TAG, "on"


def load_policy_yaml(content: str | bytes | IO[str] | IO[bytes]) -> Any:
    """Load a policy document from YAML.

    Args:
        content: YAML text or an open file.

    Returns:
        The document as plain Python values, ``None`` when it is empty.

    Raises:
        yaml.YAMLError: The text is not valid YAML or uses an unsafe tag.
    """
    # The steps of ``yaml.safe_load``, with the key corrected in between.
    loader = yaml.SafeLoader(content)
    try:
        node = loader.get_single_node()
        if node is None:
            return None
        _name_rule_targets(node)
        return loader.construct_document(node)
    finally:
        loader.dispose()

"""Compare two local SBOM inventories independently of audit verdicts."""

import argparse
import json
import re
import zlib
from itertools import chain
from pathlib import Path
from typing import Any, Iterator, Sequence

from preloop.cra import sbom_measure as measure

# A name maps to (version, group, versionless purl), or None if ambiguous.
Inventory = dict[str, tuple[str, str, str] | None]


def _components(items: Any, nested: bool) -> Iterator[dict[str, Any]]:
    """Keep duplicates visible and reject malformed inventories."""
    if not isinstance(items, list):
        raise ValueError("missing or invalid component list")
    for item in items:
        if not isinstance(item, dict):
            raise ValueError("invalid component")
        yield item
        if nested and "components" in item:
            yield from _components(item["components"], True)


def _purl(item: dict[str, Any], cdx: bool) -> str | None:
    """Strip only the version, retaining qualifiers and subpaths."""
    if cdx:
        value = item.get("purl", "")
    else:
        refs = [
            ref.get("referenceLocator")
            for ref in item.get("externalRefs", [])
            if isinstance(ref, dict) and ref.get("referenceType") == "purl"
        ]
        if len(refs) > 1:
            return None
        value = refs[0] if refs else ""
    if not isinstance(value, str):
        raise ValueError("invalid package URL")
    return re.sub(r"^([^?#]*?)@[^?#]*", r"\1", value, count=1)


def _inventory(path: Path, artifact: dict[str, str]) -> tuple[str, Inventory]:
    """Read a bounded artifact and index its non-root components."""
    artifact["path"] = str(path)
    with path.open("rb") as stream:
        raw = stream.read(measure._MAX_SBOM_BYTES + 1)
    doc, reason = measure._decode_document(raw)
    if not isinstance(doc, dict):
        raise ValueError(reason or "expected a JSON object")
    artifact["sha256"] = measure._sha256(raw)
    kind = measure._classify(doc)
    cdx = kind == "cyclonedx"
    if cdx and doc.get("specVersion") in measure._CDX_VERSIONS:
        root = doc.get("metadata", {}).get("component", {})
        roots = {root.get("bom-ref")}
        # Unlike measurement, retain repeated bom-refs for ambiguity checks.
        top = doc.get("components", [] if "components" in root else None)
        components: Iterator[dict[str, Any]] = chain(
            _components(top, True), _components(root.get("components", []), True)
        )
    elif kind == "spdx" and doc["spdxVersion"] in measure._SPDX_VERSIONS:
        roots = measure._spdx_root_ids(doc)
        components = _components(doc.get("packages"), False)
    else:
        raise ValueError("unsupported SBOM format or version")

    index: Inventory = {}
    for item in components:
        ref = item.get("bom-ref" if cdx else "SPDXID")
        if ref and ref in roots:
            continue
        name = item.get("name")
        if not isinstance(name, str) or not name.strip():
            raise ValueError("missing component name")
        version = item.get("version" if cdx else "versionInfo")
        purl = _purl(item, cdx)
        if (
            purl is None
            or name in index
            or not isinstance(version, str)
            or not version.strip()
            or version == "NOASSERTION"
        ):
            index[name] = None
        else:
            index[name] = (version, item.get("group", ""), purl)
    return "cyclonedx" if cdx else "spdx", index


def _delta(old: Inventory, new: Inventory) -> dict[str, list[Any]]:
    """Compare exact names only when both sides support a unique match."""
    result: dict[str, list[Any]] = {
        "added": [],
        "removed": [],
        "changed": [],
        "ambiguous": [],
    }
    for name in sorted(old.keys() | new.keys()):
        before, after = old.get(name), new.get(name)
        if (name in old and before is None) or (name in new and after is None):
            result["ambiguous"].append(name)
        elif before and after:
            if before[1:] != after[1:]:
                result["ambiguous"].append(name)
            elif before[0] != after[0]:
                result["changed"].append(
                    {"name": name, "from": before[0], "to": after[0]}
                )
        elif after:
            result["added"].append({"name": name, "version": after[0]})
        elif before:
            result["removed"].append({"name": name, "version": before[0]})
    return result


def main(argv: Sequence[str] | None = None) -> int:
    """Print a standalone JSON comparison or explain why it is unavailable."""
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--candidate", required=True, type=Path)
    args = parser.parse_args(argv)
    result: dict[str, Any] = {"candidate": {}, "baseline": {}}
    role = "candidate"
    try:
        kind, new = _inventory(args.candidate, result[role])
        role = "baseline"
        if args.baseline is None:
            raise ValueError("supply --baseline")
        previous, old = _inventory(args.baseline, result[role])
        if previous != kind:
            raise ValueError("format differs from candidate")
    except (
        OSError,
        ValueError,
        RecursionError,
        zlib.error,
        TypeError,
        AttributeError,
    ) as exc:
        result.update(status="comparison unavailable", reason=f"{role}: {exc}")
        print(json.dumps(result, sort_keys=True))
        return 1
    print(json.dumps({**result, **_delta(old, new)}, sort_keys=True, indent=2))
    return 0

"""Offline inventory comparison through the dependency-free CLI."""

import hashlib
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

FIXTURES = Path(__file__).parents[1] / "fixtures" / "sbom"
OLD = FIXTURES / "firmware-417.cdx.json"
NEW = FIXTURES / "firmware-418.cdx.json"


def run_compare(old: Path | None, new: Path, code: int = 0) -> dict[str, Any]:
    """Run without site packages to exercise lazy imports."""
    args = ["--baseline", str(old)] if old else []
    result = subprocess.run(
        [
            sys.executable,
            "-S",
            "-m",
            "preloop.cra",
            "compare",
            *args,
            "--candidate",
            str(new),
        ],
        cwd=FIXTURES.parents[2],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == code, result.stderr
    body = json.loads(result.stdout)
    assert isinstance(body, dict)
    return body


def test_firmware_example() -> None:
    result = run_compare(OLD, NEW)
    assert result == run_compare(OLD, NEW)
    for role, path in (("baseline", OLD), ("candidate", NEW)):
        assert result[role] == {
            "path": str(path),
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        }
    assert result["added"] == [{"name": "radio", "version": "2"}]
    assert result["removed"] == [{"name": "serial", "version": "2"}]
    assert result["changed"] == [{"name": "codec", "from": "1.0", "to": "1.1"}]
    assert result["ambiguous"] == []


@pytest.mark.parametrize(
    "data",
    [
        None,
        "",
        "bad",
        '{"spdxVersion":"SPDX-2.3","packages":[]}',
        '{"bomFormat":"CycloneDX","specVersion":"1.5"}',
    ],
)
def test_unavailable(tmp_path: Path, data: str | None) -> None:
    path = tmp_path / "old.json"
    if data:
        path.write_text(data)
    result = run_compare(path if data is not None else None, NEW, 1)
    assert result["status"] == "comparison unavailable"
    assert "baseline" in result["reason"]
    assert "added" not in result


def test_spdx_ambiguity(tmp_path: Path) -> None:
    old, new = tmp_path / "old", tmp_path / "new"
    for path, versions in ((old, ["2", "1"]), (new, ["3"])):
        packages = [{"SPDXID": "SPDXRef-root", "name": "product"}, {"name": "unknown"}]
        packages.extend({"name": "lib", "versionInfo": v} for v in versions)
        path.write_text(
            json.dumps(
                {
                    "spdxVersion": "SPDX-2.3",
                    "documentDescribes": ["SPDXRef-root"],
                    "packages": packages,
                }
            )
        )
    result = run_compare(old, new)
    assert result["ambiguous"] == ["lib", "unknown"]
    assert result["changed"] == result["removed"] == result["added"] == []


def test_nested_conflicts(tmp_path: Path) -> None:
    """Do not pair conflicting packages or discard repeated local references."""
    doc = json.loads(NEW.read_bytes())
    doc["components"][0]["purl"] = "pkg:generic/other/codec@1.1"
    doc["metadata"]["component"]["components"] = [
        {"name": "serial", "version": v, "bom-ref": "same"} for v in ("1", "2")
    ]
    path = tmp_path / "new.json"
    path.write_text(json.dumps(doc))
    result = run_compare(OLD, path)
    assert result["ambiguous"] == ["codec", "serial"]
    assert result["changed"] == result["removed"] == []
    doc["components"].reverse()
    path.write_text(json.dumps(doc))
    assert run_compare(OLD, path)["ambiguous"] == ["codec", "serial"]


def test_bad_candidate(tmp_path: Path) -> None:
    result = run_compare(OLD, tmp_path / "missing", 1)
    assert "candidate" in result["reason"]
    assert "removed" not in result

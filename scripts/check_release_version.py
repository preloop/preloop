#!/usr/bin/env python3
"""Verify that committed release metadata agrees with VERSION."""

from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

JSON_FIELDS = {
    "codemeta.json": [("version",)],
    "frontend/package.json": [("version",)],
    "frontend/package-lock.json": [("version",), ("packages", "", "version")],
    "server.json": [("version",)],
}
TEXT_FIELDS = {
    "CITATION.cff": {"version": r'^version: "([^"]+)"$'},
    "cli/internal/version/check.go": {"Version": r'^\tVersion = "([^"]+)"$'},
    "helm/preloop/Chart.yaml": {
        "version": r"^version: (\S+)$",
        "appVersion": r'^appVersion: "([^"]+)"$',
    },
    "openapi.yaml": {"info.version": r"^info:\n(?:^  .*\n)*?^  version: (\S+)$"},
}


def check_release_version(root: Path = ROOT, *, expected: str | None = None) -> None:
    """Check all release copies and identify any fields that differ.

    Args:
        root: Repository root containing VERSION and release metadata.
        expected: Optional version requested by the release script.

    Raises:
        SystemExit: If VERSION or any release metadata is missing or inconsistent.
    """
    version = (root / "VERSION").read_text(encoding="utf-8").strip()
    if not version or (expected is not None and version != expected):
        raise SystemExit(
            f"VERSION: expected {expected or 'a version'}, found {version!r}"
        )

    errors = []
    for filename, fields in JSON_FIELDS.items():
        try:
            data = json.loads((root / filename).read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            errors.append(f"{filename}: {error}")
            continue
        for field in fields:
            value = data
            try:
                for key in field:
                    value = value[key]
            except (KeyError, TypeError):
                value = None
            if value != version:
                errors.append(f"{filename} {field!r}: found {value!r}")

    for filename, fields in TEXT_FIELDS.items():
        try:
            content = (root / filename).read_text(encoding="utf-8")
        except (OSError, ValueError) as error:
            errors.append(f"{filename}: {error}")
            continue
        for field, pattern in fields.items():
            values = re.findall(pattern, content, re.MULTILINE)
            if values != [version]:
                errors.append(f"{filename} {field}: found {values or 'no value'}")

    if errors:
        raise SystemExit(f"Expected VERSION {version} in:\n" + "\n".join(errors))


if __name__ == "__main__":
    check_release_version()

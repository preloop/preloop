"""Check which paths local TypeScript formatting receives."""

import shlex
import subprocess
from pathlib import Path

import yaml


def test_frontend_format_receives_only_selected_paths(tmp_path: Path) -> None:
    """Preserve path boundaries and the frontend working directory."""
    root = Path(__file__).resolve().parents[2]
    config = yaml.safe_load((root / ".pre-commit-config.yaml").read_text())
    hook = next(
        hook
        for repo in config["repos"]
        for hook in repo["hooks"]
        if hook["id"] == "frontend-format"
    )
    assert hook.get("pass_filenames", True)
    frontend = tmp_path / "frontend"
    formatter = frontend / "node_modules/.bin/prettier"
    formatter.parent.mkdir(parents=True)
    formatter.write_text('#!/bin/sh\npwd\nprintf "%s\\n" "$@"\n')
    formatter.chmod(0o755)
    paths = ["src/first.ts", "src/a folder/second [1].ts"]
    result = subprocess.run(
        [*shlex.split(hook["entry"]), *(f"frontend/{path}" for path in paths)],
        cwd=tmp_path,
        check=True,
        text=True,
        capture_output=True,
    )
    assert result.stdout.splitlines() == [str(frontend), "--write", "--", *paths]

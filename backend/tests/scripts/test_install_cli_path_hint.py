"""The CLI installer prints a command that really puts the CLI on PATH."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

INSTALLER = Path(__file__).resolve().parents[3] / "scripts/install-cli.sh"


def _hint(home: Path, shell: str | None, os_name: str, bin_dir: Path) -> str:
    """Run only the installer's hint function."""
    text = INSTALLER.read_text()
    start = text.index("print_path_fix() {")
    function = text[start : text.index("\n}\n", start) + 3]
    # dash is sh on Debian. Unlike bash it does not set SHELL by itself.
    return subprocess.run(
        [shutil.which("dash") or "sh", "-eu", "-c", function + "print_path_fix"],
        env={
            "PATH": os.environ["PATH"],
            "HOME": str(home),
            **({"SHELL": shell} if shell else {}),
            "OS": os_name,
            "BIN_DIR": str(bin_dir),
        },
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    ).stdout


@pytest.mark.parametrize(
    ("shell", "os_name", "startup_file"),
    [
        ("/bin/zsh", "darwin", ".zshrc"),
        ("/bin/bash", "linux", ".bashrc"),
        ("/bin/bash", "darwin", ".bash_profile"),
        ("/bin/dash", "linux", ".profile"),
        # Containers often leave SHELL unset.
        (None, "linux", ".profile"),
    ],
)
def test_the_printed_command_fixes_path_now_and_later(
    tmp_path: Path, shell: str | None, os_name: str, startup_file: str
) -> None:
    bin_dir = tmp_path / ".local/bin"
    bin_dir.mkdir(parents=True)
    tool = bin_dir / "preloop"
    tool.write_text("#!/bin/sh\necho found\n")
    tool.chmod(0o755)
    note, command = _hint(tmp_path, shell, os_name, bin_dir).splitlines()
    assert "is not on your PATH" in note

    env = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path)}
    now = subprocess.run(
        ["sh", "-c", f"{command}\npreloop"], env=env, capture_output=True, text=True
    )
    later = subprocess.run(
        ["sh", "-c", f'. "$HOME/{startup_file}"\npreloop'],
        env=env,
        capture_output=True,
        text=True,
    )
    assert (now.stdout, later.stdout) == ("found\n", "found\n")


def test_fish_gets_its_own_command(tmp_path: Path) -> None:
    hint = _hint(tmp_path, "/usr/bin/fish", "linux", tmp_path / ".local/bin")
    assert hint.splitlines()[1] == '  fish_add_path "$HOME/.local/bin"'
    if shutil.which("fish"):
        subprocess.run(["fish", "-n", "-c", hint.splitlines()[1]], check=True)

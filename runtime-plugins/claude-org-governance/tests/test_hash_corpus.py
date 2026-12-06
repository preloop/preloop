"""The sh tree hash equals the CLI's for every case of the shared corpus."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from conftest import pwsh_binary


def materialize(command: list[str]) -> list[str]:
    """Run a corpus materializer and return the case names it prints.

    Raises:
        AssertionError: the materializer failed; its stderr is in the message.
    """
    done = subprocess.run(command, capture_output=True, text=True)
    assert done.returncode == 0, f"{command[-2]} failed: {done.stderr}"
    return done.stdout.split()


CORPUS = Path(__file__).parent / "hash-corpus"
LIB = Path(__file__).parent.parent / "plugins" / "preloop" / "scripts" / "lib.sh"


def expected() -> dict[str, tuple[str, str]]:
    """Expected (hash, status) per case, written by the Go test."""
    rows = {}
    for line in (CORPUS / "expected.tsv").read_text().splitlines():
        if line.startswith("#"):
            continue
        name, digest, status = line.split("\t")
        rows[name] = (digest, status)
    return rows


@pytest.fixture(scope="module")
def sh_hashes(
    tmp_path_factory: pytest.TempPathFactory, restricted_bin: Path
) -> dict[str, tuple[str, str]]:
    """Materialize the corpus with the sh materializer and hash every case
    with lib.sh under the restricted PATH."""
    skills = tmp_path_factory.mktemp("corpus") / "skills"
    names = materialize(["sh", str(CORPUS / "materialize.sh"), str(skills)])
    script = (
        f'. "{LIB}"\n'
        'for c in "$@"; do r=$(tree_hash "$SKILLS/$c" "$SKILLS");'
        ' printf "%s\\t%s\\n" "$c" "$r"; done'
    )
    out = subprocess.run(
        ["sh", "-c", script, "sh", *names],
        check=True,
        capture_output=True,
        text=True,
        env={
            "PATH": str(restricted_bin),
            "SKILLS": str(skills),
            "TMPDIR": str(skills.parent),
            "PRELOOP_DISABLE_TELEMETRY": "true",
        },
    )
    assert out.stderr == ""
    rows = {}
    for line in out.stdout.splitlines():
        name, digest, status = line.split("\t")
        rows[name] = (digest, status)
    return rows


@pytest.mark.parametrize("case", sorted(expected()))
def test_sh_tree_hash_equals_cli(
    case: str, sh_hashes: dict[str, tuple[str, str]]
) -> None:
    """protects=the hash the plugin reports for a skill or plugin equals the
    CLI's byte for byte, so an approval pinned from either layer matches the
    other (criterion 2); fails_when=encoding, sort order, link handling or a
    bound differs for this case; no_claim=expected values come from the Go
    test over the same case file (cli/internal/cmd/
    agents_inventory_extension_hash_corpus_test.go); names with tabs or
    newlines are not in the corpus."""
    assert len(expected()) >= 12
    assert sh_hashes[case] == expected()[case]


@pytest.fixture(scope="module")
def ps_hashes(tmp_path_factory: pytest.TempPathFactory) -> dict[str, tuple[str, str]]:
    """Materialize the corpus with the PowerShell materializer and hash every
    case with lib.ps1."""
    pwsh = pwsh_binary()
    if not pwsh:
        pytest.skip("PowerShell is not installed")
    skills = tmp_path_factory.mktemp("ps-corpus") / "skills"
    names = materialize(
        [pwsh, "-NoProfile", "-File", str(CORPUS / "materialize.ps1"), str(skills)]
    )
    script = (
        ". ([scriptblock]::Create([IO.File]::ReadAllText("
        "(Join-Path $env:CLAUDE_PLUGIN_ROOT 'scripts/lib.ps1'))))\n"
        "foreach ($c in $env:CASES.Split(' ')) {"
        " $r = Get-TreeHash (Join-Path $env:SKILLS $c) $env:SKILLS;"
        ' [Console]::Out.Write("$c`t$($r[0])`t$($r[1])`n") }'
    )
    out = subprocess.run(
        [pwsh, "-NoProfile", "-NonInteractive", "-Command", script],
        check=True,
        capture_output=True,
        text=True,
        env={
            **os.environ,
            "CLAUDE_PLUGIN_ROOT": str(LIB.parent.parent),
            "SKILLS": str(skills),
            "CASES": " ".join(names),
        },
    )
    assert out.stderr == ""
    rows = {}
    for line in out.stdout.splitlines():
        name, digest, status = line.split("\t")
        rows[name] = (digest, status)
    return rows


@pytest.mark.parametrize("case", sorted(expected()))
def test_powershell_tree_hash_equals_cli(
    case: str, ps_hashes: dict[str, tuple[str, str]]
) -> None:
    """protects=the PowerShell twin reports the same hash as the CLI for this
    case (criterion 2); fails_when=UTF-8 byte ordering, link resolution or a
    bound differs from Go; no_claim=on macOS and Linux this runs PowerShell 7;
    Windows PowerShell 5.1 runs it in the Windows job."""
    assert ps_hashes[case] == expected()[case]

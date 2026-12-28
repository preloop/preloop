#!/usr/bin/env python3
"""Pack the public source of Preloop for the workspace of the Preloop agent.

Runs while the server image is built and needs only the standard library. The
archive holds what is listed here and nothing else: source text below four
directories of the open-source repository. A build that also has other source
at hand, or a local file nobody meant to ship, cannot add to it by accident.

    python -I scripts/pack_source.py <root of the public repository> <archive>
"""

import gzip
import os
import sys
import tarfile
from collections.abc import Iterator
from pathlib import Path

#: The directories of the public repository the agent may read.
TREES = (
    "backend/preloop",
    "backend/presets",
    "cli",
    "frontend/src",
    "runtime-plugins",
)
#: Tells the agent which version it reads. Its presence says the tree is whole.
MARKER = "VERSION"
SUFFIXES = frozenset(
    ".css .go .html .j2 .js .json .md .mjs .py .sh .toml .ts .txt .yaml .yml".split()
)
#: Generated, vendored, tests and history: large, and no answer is only there.
SKIPPED_DIRECTORIES = frozenset(
    "__pycache__ build dist fixtures generated node_modules static test testdata "
    "test-helpers tests vendor versions".split()
)
#: Not source, or a copy of what the agent reads through its own lookups. A
#: file with instructions for coding agents would be taken as instructions.
SKIPPED_FILES = frozenset(
    "AGENTS.md CLAUDE.md CONTEXT.md GEMINI.md docs_index.json example_session.json "
    "model_prices.json package-lock.json".split()
)
TEST_ENDINGS = (".test.ts", ".test.js", ".test.mjs", "_test.go")
#: Source that is not public lives under this name in some builds.
PRIVATE = "proprietary"
MAX_FILE_BYTES = 1024 * 1024


def _included(name: str) -> bool:
    """Whether a file name is one of source text."""
    return (
        not name.startswith((".", "test_"))
        and name not in SKIPPED_FILES
        and not name.endswith(TEST_ENDINGS)
        and Path(name).suffix in SUFFIXES
    )


def source_files(root: Path) -> Iterator[Path]:
    """List the files to pack, in a stable order, relative to ``root``.

    Links are never followed or packed, whatever they point to.

    Args:
        root: Root of the public repository.

    Yields:
        Paths below ``TREES``.

    Raises:
        ValueError: A tree is missing, or source that is not public is in it.
    """
    for tree in TREES:
        top = root / tree
        if not top.is_dir() or top.is_symlink():
            raise ValueError(f"{tree} is missing from the source to pack")
        for directory, names, files in os.walk(top):
            if PRIVATE in names or PRIVATE in files:
                raise ValueError(f"{directory} holds source that is not public")
            here = Path(directory)
            names[:] = sorted(
                name
                for name in names
                if name not in SKIPPED_DIRECTORIES
                and not name.startswith(".")
                and not (here / name).is_symlink()
            )
            for name in sorted(files):
                path = here / name
                if (
                    _included(name)
                    and not path.is_symlink()
                    and path.stat().st_size <= MAX_FILE_BYTES
                ):
                    yield path.relative_to(root)


def pack(root: Path, archive: Path) -> int:
    """Write the archive. The same source always gives the same bytes.

    Args:
        root: Root of the public repository.
        archive: The file to write.

    Returns:
        How many source files it holds.
    """
    count = 0
    with (
        archive.open("wb") as raw,
        gzip.GzipFile(filename="", fileobj=raw, mode="wb", mtime=0) as packed,
        tarfile.open(fileobj=packed, mode="w") as tar,
    ):
        # The marker comes last, so a partial copy never looks complete.
        for path in (*source_files(root), Path(MARKER)):
            entry = tarfile.TarInfo(path.as_posix())
            entry.size, entry.mode = (root / path).stat().st_size, 0o444
            with (root / path).open("rb") as content:
                tar.addfile(entry, content)
            count += 1
    return count - 1


def main() -> int:
    """Pack the tree named on the command line."""
    root, archive = Path(sys.argv[1]), Path(sys.argv[2])
    count = pack(root, archive)
    print(f"Packed {count} source files, {archive.stat().st_size} bytes")
    return 0


if __name__ == "__main__":
    sys.exit(main())

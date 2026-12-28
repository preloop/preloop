"""What the image build packs for the Preloop agent, and what it never packs."""

import importlib.util
import os
import tarfile
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "pack_source.py"


def _load() -> ModuleType:
    """Import the build script by its path."""
    spec = importlib.util.spec_from_file_location("pack_source", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


pack_source = _load()


def _write(root: Path, *names: str) -> None:
    """Create small files below a directory."""
    for name in names:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"text of {name}\n")


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    """Build a small copy of the public repository's layout."""
    root = tmp_path / "public"
    _write(root, "VERSION", *(f"{name}/kept.py" for name in pack_source.TREES))
    return root


def _names(archive: Path) -> list[str]:
    """List an archive's entries."""
    with tarfile.open(archive) as tar:
        return tar.getnames()


def test_only_public_source_text_is_packed(tree: Path, tmp_path: Path) -> None:
    """Settings, keys, tests, bundles and other directories stay out."""
    _write(
        tree,
        ".env",
        "helm/preloop/values.yaml",
        "docker-compose.yml",
        "plugins/private.py",
        "backend/.env",
        "backend/tests/test_x.py",
        "backend/preloop/.env",
        "backend/preloop/.hidden/kept.py",
        "backend/preloop/server.pem",
        "backend/preloop/id_rsa",
        "backend/preloop/AGENTS.md",
        "backend/preloop/static/bundle.js",
        "backend/preloop/__pycache__/kept.cpython-311.pyc",
        "backend/preloop/models/alembic/versions/one.py",
        "frontend/src/generated/docs-index.ts",
        "frontend/src/view.test.ts",
        "frontend/src/view.ts",
        "cli/node_modules/x/index.js",
        "cli/internal/run_test.go",
    )
    outside = tmp_path / "server-secret.py"
    outside.write_text("never")
    (tree / "backend/preloop/link.py").symlink_to(outside)
    (tree / "backend/preloop/linked").symlink_to(tmp_path)
    archive = tmp_path / "source.tar.gz"

    count = pack_source.pack(tree, archive)

    names = _names(archive)
    expected = {f"{name}/kept.py" for name in pack_source.TREES}
    assert set(names) == expected | {"frontend/src/view.ts", "VERSION"}
    assert count == len(names) - 1
    # A copy that broke off has no marker, so it never passes for the whole.
    assert names[-1] == "VERSION"
    with tarfile.open(archive) as tar:
        assert all(entry.isreg() and entry.mode == 0o444 for entry in tar)


@pytest.mark.parametrize("link", [True, False])
def test_a_tree_with_private_source_is_refused(
    tree: Path, tmp_path: Path, link: bool
) -> None:
    """An image that already holds it, or a link to it, stops the build."""
    private = tree / "backend/preloop/plugins/proprietary"
    private.parent.mkdir()
    if link:
        private.symlink_to(tmp_path)
    else:
        _write(private, "secret.py")
    with pytest.raises(ValueError, match="not public"):
        pack_source.pack(tree, tmp_path / "source.tar.gz")


def test_a_missing_tree_stops_the_build(tree: Path, tmp_path: Path) -> None:
    """A half-packed source would let the agent say that a thing is missing."""
    (tree / "cli/kept.py").unlink()
    (tree / "cli").rmdir()
    with pytest.raises(ValueError, match="cli is missing"):
        pack_source.pack(tree, tmp_path / "source.tar.gz")


def test_the_same_source_gives_the_same_bytes(tree: Path, tmp_path: Path) -> None:
    """The image layer changes only when the source does."""
    first, second = tmp_path / "one.tar.gz", tmp_path / "two.tar.gz"
    pack_source.pack(tree, first)
    os.utime(tree / "cli/kept.py", (1, 1))
    pack_source.pack(tree, second)
    assert first.read_bytes() == second.read_bytes()


def test_the_image_packs_only_what_the_script_lists() -> None:
    """The build stage gets the listed trees by name, never the whole context."""
    dockerfile = ROOT / "Dockerfile"
    if not dockerfile.is_file():
        pytest.skip("not a full checkout")
    recipe = dockerfile.read_text()
    stage = recipe.split("AS source\n")[1].split("\nFROM ")[0]
    copied = {
        line.split()[1].rstrip("/")
        for line in stage.splitlines()
        if line.startswith("COPY ")
    }
    assert copied == {*pack_source.TREES, "VERSION", "scripts/pack_source.py"}
    assert "COPY --from=source /preloop-source.tar.gz ./" in recipe


def test_this_repository_packs_to_a_bounded_size(tmp_path: Path) -> None:
    """The real trees hold what the agent looks for and stay small."""
    trees = [ROOT / name for name in pack_source.TREES]
    if not all(tree.is_dir() for tree in trees):
        pytest.skip("not a full checkout")
    if (ROOT / "backend/preloop/plugins" / pack_source.PRIVATE).exists():
        pytest.skip("a checkout with other source is never packed")
    files = {path.as_posix(): path for path in pack_source.source_files(ROOT)}
    assert "backend/preloop/config.py" in files
    assert "backend/preloop/services/classifier_detector/__init__.py" in files
    assert not any("/tests/" in name or "/static/" in name for name in files)
    # About 60 MB unpacked. A new bundle or fixture would show up here.
    assert sum((ROOT / name).stat().st_size for name in files) < 80_000_000

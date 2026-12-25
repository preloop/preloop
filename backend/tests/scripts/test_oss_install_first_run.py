"""First-run promises of the OSS installer: readiness, secrets, Compose files."""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[3]
INSTALLER = REPO_ROOT / "scripts/install-oss.sh"
RELEASE_COMPOSE = REPO_ROOT / "docker-compose.release.yaml"

STUBS = """
docker_preflight() { :; }
curl() {
  case "$*" in
    *127.0.0.1:3000/api/v1/health*)
      echo probe >> "$PROBES"
      [ "$(wc -l < "$PROBES")" -gt "$FAILING_PROBES" ]
      ;;
    *) cp "$RELEASE_COMPOSE" "$4" ;;
  esac
}
docker() {
  printf '%s\\n' "$*" >> "$DOCKER_CALLS"
  case "$*" in
    "compose version"* | info*) ;;
    *) printf '%s\\n' "$COMPOSE_FILE" >> "${DOCKER_CALLS%-calls}-files" ;;
  esac
}
sleep() { :; }
reset_registration_if_fresh_db() { :; }
"""


def _install(
    home: Path,
    *,
    failing_probes: int = 0,
    stubs: str = "",
    umask: int = 0o022,
    **settings: str,
) -> subprocess.CompletedProcess[str]:
    """Run the installer's main path without Docker or network access.

    Args:
        home: Scratch home directory.
        failing_probes: How many readiness checks fail before one succeeds.
        stubs: Extra shell definitions, applied last.
        umask: The umask of the user who runs the installer.
        **settings: Environment overrides.

    Returns:
        The finished process.
    """
    home.mkdir(exist_ok=True)
    prelude = INSTALLER.read_text().rsplit('main "$@"', 1)[0]
    probes = home / "probes"
    probes.write_text("")
    return subprocess.run(
        ["sh", "-c", f"umask {umask:04o}\n{prelude}{STUBS}{stubs}\nmain"],
        env={
            "PATH": os.environ["PATH"],
            "HOME": str(home),
            "PRELOOP_DISABLE_TELEMETRY": "true",
            "PRELOOP_VERSION": "1.0.2",
            "PRELOOP_URL": "http://localhost:3000",
            "PRELOOP_SKIP_SMTP": "1",
            "PRELOOP_SKIP_ADMIN": "1",
            "PRELOOP_BOOTSTRAP_TOKEN": "synthetic-setup-token",
            "RELEASE_COMPOSE": str(RELEASE_COMPOSE),
            "PROBES": str(probes),
            "FAILING_PROBES": str(failing_probes),
            "DOCKER_CALLS": str(home / "docker-calls"),
            **settings,
        },
        capture_output=True,
        text=True,
        timeout=30,
    )


def _env_file(home: Path) -> Path:
    return home / ".preloop-oss/.env"


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def test_the_link_is_printed_only_after_sign_in_works(tmp_path: Path) -> None:
    result = _install(tmp_path, failing_probes=3)
    assert result.returncode == 0, result.stderr
    waiting = result.stdout.index("Waiting for Preloop to answer")
    ready = result.stdout.index("ready after")
    link = result.stdout.index("/register#bootstrap=")
    assert waiting < ready < link
    assert "is running in" in result.stdout
    assert len((tmp_path / "probes").read_text().splitlines()) == 4


def test_a_long_wait_says_that_it_is_still_going(tmp_path: Path) -> None:
    """The clock moves 20 seconds per reading."""
    clock = """
date() {
  [ "$1" = +%s ] || { command date "$@"; return; }
  echo tick >> "$HOME/clock"; echo $(($(wc -l < "$HOME/clock") * 20))
}
"""
    result = _install(tmp_path, failing_probes=2, stubs=clock)
    assert result.returncode == 0, result.stderr
    assert "  still starting (20s)\n" in result.stdout


def test_a_start_that_never_finishes_explains_what_to_check(tmp_path: Path) -> None:
    result = _install(tmp_path, failing_probes=10**6, PRELOOP_START_TIMEOUT="0")
    assert result.returncode == 1
    out = result.stdout
    assert "is running in" not in out
    assert "Next steps, once Preloop answers:" in out
    explanation = out[out.index("did NOT answer within 0 seconds") :]
    for hint in ("docker compose ps -a", "logs --tail 50 migrate api", "port 3000"):
        assert hint in explanation


def test_readiness_is_checked_after_the_first_user_restarts_the_api(
    tmp_path: Path,
) -> None:
    """Closing signups recreates the API; an earlier check would be stale."""
    result = _install(
        tmp_path,
        stubs='console_ready() { echo probe >> "$DOCKER_CALLS"; }',
        PRELOOP_SKIP_ADMIN="",
        PRELOOP_ADMIN_USERNAME="admin",
        PRELOOP_ADMIN_EMAIL="admin@example.com",
        PRELOOP_ADMIN_PASSWORD="synthetic-password",
    )
    assert result.returncode == 0, result.stderr
    calls = (tmp_path / "docker-calls").read_text().splitlines()
    assert calls[-1] == "probe"
    assert calls[-2].endswith("up -d api")


def test_env_file_is_private_on_a_fresh_install(tmp_path: Path) -> None:
    assert _install(tmp_path).returncode == 0
    assert _mode(_env_file(tmp_path)) == 0o600


def test_upgrade_tightens_an_existing_env_file(tmp_path: Path) -> None:
    assert _install(tmp_path).returncode == 0
    _env_file(tmp_path).chmod(0o644)
    leftover = tmp_path / ".preloop-oss/.env.tmp"
    leftover.write_text("")
    leftover.chmod(0o644)
    secret = [
        line
        for line in _env_file(tmp_path).read_text().splitlines()
        if line.startswith("SECRET_KEY=")
    ]
    result = _install(tmp_path, PRELOOP_VERSION="1.0.3", SMTP_HOST="smtp.example.com")
    assert result.returncode == 0, result.stderr
    assert _mode(_env_file(tmp_path)) == 0o600
    assert secret[0] in _env_file(tmp_path).read_text().splitlines()
    backups = list((tmp_path / ".preloop-oss/backups").iterdir())
    assert backups and all(_mode(path) == 0o600 for path in backups)


def _compose_files(home: Path) -> list[str]:
    values = [
        line.split("=", 1)[1]
        for line in _env_file(home).read_text().splitlines()
        if line.startswith("COMPOSE_FILE=")
    ]
    assert len(values) == 1
    return values[0].split(":")


def test_plain_compose_commands_load_every_installed_file(tmp_path: Path) -> None:
    """The settings of issue #2812 survive a plain ``docker compose up -d``."""
    base = ["docker-compose.yaml", "docker-compose.auth.yaml"]
    assert _install(tmp_path).returncode == 0
    assert _compose_files(tmp_path) == base
    install = tmp_path / ".preloop-oss"
    (install / "extra.yaml").write_text("services: {}\n")
    (install / "docker-compose.override.yaml").write_text("services: {}\n")
    text = _env_file(tmp_path).read_text()
    _env_file(tmp_path).write_text(
        text.replace(":".join(base), ":".join([*base, "extra.yaml"]))
    )
    for _ in range(2):
        assert _install(tmp_path).returncode == 0
        assert _compose_files(tmp_path) == [
            *base,
            "extra.yaml",
            "docker-compose.override.yaml",
        ]


def test_tls_install_keeps_the_auth_settings_in_every_compose_call(
    tmp_path: Path,
) -> None:
    result = _install(
        tmp_path,
        stubs="caa_forbids_letsencrypt() { return 0; }",
        PRELOOP_URL="https://preloop.example.com",
    )
    assert result.returncode == 0, result.stderr
    files = [
        "docker-compose.yaml",
        "docker-compose.auth.yaml",
        "docker-compose.tls.yaml",
    ]
    assert _compose_files(tmp_path) == files
    calls = (tmp_path / "docker-calls").read_text().splitlines()
    assert any("certonly" in call for call in calls)
    used = (tmp_path / "docker-files").read_text().splitlines()
    assert set(used) == {":".join(files)}


def test_the_installer_uses_the_files_it_saves(tmp_path: Path) -> None:
    """Its own commands and later plain ones manage the same services."""
    install = tmp_path / ".preloop-oss"
    install.mkdir(parents=True)
    (install / "docker-compose.override.yaml").write_text("services: {}\n")
    assert _install(tmp_path, COMPOSE_FILE="unrelated.yaml").returncode == 0
    saved = ":".join(_compose_files(tmp_path))
    assert saved.endswith(":docker-compose.override.yaml")
    used = (tmp_path / "docker-files").read_text().splitlines()
    assert set(used) == {saved}

    # A file the operator has deleted must not stop every later command.
    (install / "docker-compose.override.yaml").unlink()
    assert _install(tmp_path).returncode == 0
    assert "docker-compose.override.yaml" not in _compose_files(tmp_path)


def test_plain_compose_passes_the_setup_token(tmp_path: Path) -> None:
    """Real Compose, no ``-f`` flags, no installer environment."""
    docker = shutil.which("docker")
    plugin = Path.home() / ".docker/cli-plugins/docker-compose"
    env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path)}
    if plugin.is_file():
        link = tmp_path / ".docker/cli-plugins/docker-compose"
        link.parent.mkdir(parents=True)
        link.symlink_to(plugin.resolve())
    if (
        docker is None
        or subprocess.run(
            [docker, "compose", "version"], env=env, capture_output=True, timeout=15
        ).returncode
    ):
        pytest.skip("Docker Compose is unavailable")
    assert _install(tmp_path).returncode == 0
    result = subprocess.run(
        [docker, "compose", "config"],
        cwd=tmp_path / ".preloop-oss",
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    api = yaml.safe_load(result.stdout)["services"]["api"]
    assert api["environment"]["PRELOOP_BOOTSTRAP_TOKEN"] == "synthetic-setup-token"
    assert "api/v1/health" in " ".join(api["healthcheck"]["test"])

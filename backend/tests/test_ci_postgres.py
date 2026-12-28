"""CI Postgres setup reuses a listening server and only creates a database."""

from __future__ import annotations

import importlib.util
import json
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from tests.ci_workflow import REPO_ROOT

_SPEC = importlib.util.spec_from_file_location(
    "ci_postgres", REPO_ROOT / "scripts" / "ci_postgres.py"
)
assert _SPEC is not None and _SPEC.loader is not None
ci_postgres = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(ci_postgres)


@pytest.fixture(autouse=True)
def isolate_runner_environment(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Keep every test away from the runner's real files and settings.

    In CI ``GITHUB_ENV`` names the job's environment file; anything appended
    there becomes ``DATABASE_URL`` for every later step of the job.
    """
    monkeypatch.setenv("RUNNER_TEMP", str(tmp_path))
    for name in (
        "GITHUB_ENV",
        "GITHUB_RUN_ID",
        "GITHUB_RUN_ATTEMPT",
        "PRELOOP_CI_SHARD",
        "PRELOOP_CI_POSTGRES_HOST",
        "PRELOOP_CI_POSTGRES_PORT",
        "PRELOOP_CI_POSTGRES_USER",
        "PRELOOP_CI_POSTGRES_PASSWORD",
        "PRELOOP_CI_MAINTENANCE_DB",
        "PRELOOP_CI_POSTGRES_CONTAINER",
        "PRELOOP_CI_SCHEMA_DUMP",
        "GITHUB_OUTPUT",
    ):
        monkeypatch.delenv(name, raising=False)


class _Cursor:
    def __init__(self, databases: set[str]) -> None:
        self.databases = databases
        self.statements: list[tuple[str, tuple[Any, ...] | None]] = []
        self._row: tuple[int, ...] | None = None

    def __enter__(self) -> _Cursor:
        return self

    def __exit__(self, *_exc: object) -> bool:
        return False

    def execute(self, sql: str, params: tuple[Any, ...] | None = None) -> None:
        self.statements.append((sql, params))
        if "pg_database" in sql:
            assert params is not None
            self._row = (1,) if params[0] in self.databases else None
            return
        if sql.startswith("CREATE DATABASE "):
            self.databases.add(sql.split()[2])
        if sql.startswith("DROP DATABASE"):
            self.databases.discard(sql.split()[-1])
        self._row = None

    def fetchone(self) -> tuple[int, ...] | None:
        return self._row

    def fetchall(self) -> list[tuple[Any, ...]]:
        return []


class _Connection:
    def __init__(self, databases: set[str]) -> None:
        self.databases = databases
        self.cursor_impl = _Cursor(databases)
        self.closed = False

    def cursor(self) -> _Cursor:
        return self.cursor_impl

    def close(self) -> None:
        self.closed = True


def test_job_database_name_rejects_non_digits() -> None:
    with pytest.raises(ValueError, match="GITHUB_RUN_ID"):
        ci_postgres.job_database_name("run", "1", "2")


def test_prepare_reuses_a_listening_server_and_only_creates_a_database(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    databases: set[str] = set()
    started: list[tuple[str, str, int]] = []
    monkeypatch.setenv("RUNNER_TEMP", str(tmp_path))
    monkeypatch.setenv("GITHUB_RUN_ID", "37987118309")
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "1")
    monkeypatch.setenv("PRELOOP_CI_SHARD", "4")
    monkeypatch.delenv("GITHUB_ENV", raising=False)

    def opener(*_args: object) -> _Connection:
        return _Connection(databases)

    def start_server(user: str, password: str, port: int, container: str) -> None:
        started.append((user, password, port, container))

    url = ci_postgres.prepare(opener=opener, start_server=start_server)

    assert started == []
    assert databases == {"preloop_ci_37987118309_1_4"}
    assert url.endswith("/preloop_ci_37987118309_1_4")
    marker = json.loads((tmp_path / "preloop-ci-postgres.json").read_text())
    assert marker["container"] is None
    assert marker["database"] == "preloop_ci_37987118309_1_4"


def test_prepare_starts_pgvector_only_when_nothing_is_listening(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    databases: set[str] = set()
    calls = {"n": 0}
    started: list[int] = []
    monkeypatch.setenv("RUNNER_TEMP", str(tmp_path))
    monkeypatch.setenv("GITHUB_RUN_ID", "15")
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "2")
    monkeypatch.setenv("PRELOOP_CI_SHARD", "18")

    def opener(*_args: object) -> _Connection:
        calls["n"] += 1
        if calls["n"] == 1:
            raise ci_postgres.PostgresUnavailableError("connection refused")
        return _Connection(databases)

    url = ci_postgres.prepare(
        opener=opener,
        start_server=lambda _user, _password, port, _container: started.append(port),
    )

    assert started == [ci_postgres.EPHEMERAL_PORT_BASE + 18]
    assert url.endswith("/preloop_ci_15_2_18")
    marker = json.loads((tmp_path / "preloop-ci-postgres.json").read_text())
    assert marker["container"] == "preloop-ci-15-2-18"
    assert marker["port"] == ci_postgres.EPHEMERAL_PORT_BASE + 18


def test_prepare_does_not_start_a_server_that_rejects_the_role(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("RUNNER_TEMP", str(tmp_path))
    monkeypatch.setenv("GITHUB_RUN_ID", "15")
    monkeypatch.setenv("PRELOOP_CI_SHARD", "1")
    started: list[int] = []

    def opener(*_args: object) -> _Connection:
        raise ci_postgres.PostgresRejectedError("password authentication failed")

    with pytest.raises(ci_postgres.PostgresRejectedError):
        ci_postgres.prepare(
            opener=opener,
            start_server=lambda _user, _password, port, _container: started.append(
                port
            ),
        )
    assert started == []


def test_drop_removes_the_job_database_and_only_an_ephemeral_container(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    databases = {"preloop_ci_15_1_3"}
    removed: list[list[str]] = []
    monkeypatch.setenv("RUNNER_TEMP", str(tmp_path))
    (tmp_path / "preloop-ci-postgres.json").write_text(
        json.dumps(
            {
                "database": "preloop_ci_15_1_3",
                "host": "127.0.0.1",
                "port": 5432,
                "user": "test_user",
                "maintenance_db": "postgres",
                "container": "preloop-ci-15-1-3",
            }
        ),
        encoding="utf-8",
    )

    def opener(*_args: object) -> _Connection:
        return _Connection(databases)

    monkeypatch.setattr(
        ci_postgres.subprocess,
        "run",
        lambda args, **_kwargs: removed.append(list(args)),
    )
    ci_postgres.drop(opener=opener)

    assert "preloop_ci_15_1_3" not in databases
    assert removed == [["docker", "rm", "-f", "preloop-ci-15-1-3"]]
    assert not (tmp_path / "preloop-ci-postgres.json").exists()


def test_drop_leaves_a_reused_server_running(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    databases = {"preloop_ci_15_1_3"}
    monkeypatch.setenv("RUNNER_TEMP", str(tmp_path))
    (tmp_path / "preloop-ci-postgres.json").write_text(
        json.dumps(
            {
                "database": "preloop_ci_15_1_3",
                "host": "127.0.0.1",
                "port": 5432,
                "user": "test_user",
                "maintenance_db": "postgres",
                "container": None,
            }
        ),
        encoding="utf-8",
    )
    ci_postgres.drop(opener=lambda *_args: _Connection(databases))
    assert databases == set()


def test_prepare_as_a_library_leaves_the_runner_env_file_alone(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Regression: a test's fake URL leaked into later steps of the CI job."""
    env_file = tmp_path / "github.env"
    env_file.write_text("", encoding="utf-8")
    monkeypatch.setenv("GITHUB_ENV", str(env_file))
    monkeypatch.setenv("GITHUB_RUN_ID", "15")
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "2")
    monkeypatch.setenv("PRELOOP_CI_SHARD", "18")

    ci_postgres.prepare(
        opener=lambda *_args: _Connection(set()), start_server=lambda *_a: None
    )

    assert env_file.read_text(encoding="utf-8") == ""


def test_main_prepare_publishes_the_three_ci_urls(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    env_file = tmp_path / "github.env"
    monkeypatch.setenv("GITHUB_ENV", str(env_file))
    env_file.write_text("", encoding="utf-8")
    monkeypatch.setattr(
        ci_postgres,
        "prepare",
        lambda: "postgresql://test_user@127.0.0.1:5432/preloop_ci_9_1_2",
    )

    assert ci_postgres.main(["ci_postgres.py", "prepare"]) == 0
    published = env_file.read_text(encoding="utf-8").splitlines()
    url = "postgresql://test_user@127.0.0.1:5432/preloop_ci_9_1_2"
    assert published == [
        f"DATABASE_URL={url}",
        f"FLOW_FEEDBACK_TEST_DATABASE_URL={url}",
        f"CHAT_TEST_DATABASE_URL={url}",
    ]


def test_prepare_url_omits_the_password(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GITHUB_RUN_ID", "9")
    monkeypatch.setenv("PRELOOP_CI_SHARD", "2")
    url = ci_postgres.prepare(
        opener=lambda *_args: _Connection(set()), start_server=lambda *_a: None
    )
    assert url == "postgresql://test_user@127.0.0.1:5432/preloop_ci_9_1_2"
    assert "test_password" not in url


def test_ephemeral_fallback_does_not_share_a_name_or_port() -> None:
    assert ci_postgres.ephemeral_host_port("4", 5432) == 15436
    assert ci_postgres.ephemeral_host_port("4", 5433) == 5433
    assert ci_postgres.ephemeral_container_name("9", "1", "4") == "preloop-ci-9-1-4"


def test_sweep_drops_only_stale_ci_databases() -> None:
    old = datetime.now(timezone.utc) - timedelta(hours=7)
    fresh = datetime.now(timezone.utc)
    dropped: list[str] = []

    class _Sweep:
        def cursor(self) -> _Sweep:
            return self

        def __enter__(self) -> _Sweep:
            return self

        def __exit__(self, *_exc: object) -> bool:
            return False

        def execute(self, sql: str, _params: object = None) -> None:
            if sql.startswith("DROP DATABASE"):
                dropped.append(sql.split()[-1])

        def fetchall(self) -> list[tuple[object, ...]]:
            return [
                ("preloop_ci_1_1_1", old),
                ("preloop_ci_2_1_1", fresh),
                ("preloop_ci_9_1_2", old),
                ("not_a_ci_database", old),
            ]

    ci_postgres._sweep_stale_databases(_Sweep(), keep="preloop_ci_9_1_2")
    assert dropped == ["preloop_ci_1_1_1"]


def test_worker_clones_come_from_the_job_database_and_are_dropped(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    databases = {"preloop_ci_15_1_3"}
    monkeypatch.setenv("RUNNER_TEMP", str(tmp_path))
    (tmp_path / "preloop-ci-postgres.json").write_text(
        json.dumps(
            {
                "database": "preloop_ci_15_1_3",
                "host": "127.0.0.1",
                "port": 5432,
                "user": "test_user",
                "maintenance_db": "postgres",
                "container": None,
            }
        ),
        encoding="utf-8",
    )
    connections: list[_Connection] = []

    def opener(*_args: Any) -> _Connection:
        connections.append(_Connection(databases))
        return connections[-1]

    clones = ci_postgres.clone_worker_databases(2, opener=opener)
    assert clones == ["preloop_ci_15_1_3_gw0", "preloop_ci_15_1_3_gw1"]
    statements = [sql for sql, _ in connections[0].cursor_impl.statements]
    assert "CREATE DATABASE preloop_ci_15_1_3_gw0 TEMPLATE preloop_ci_15_1_3" in (
        statements
    )
    assert all(c.closed for c in connections)
    ci_postgres.drop(opener=opener)
    assert databases == set()


def test_stale_sweep_matches_worker_clones() -> None:
    assert ci_postgres._CI_DATABASE_NAME.fullmatch("preloop_ci_1_1_2_gw11")
    assert not ci_postgres._CI_DATABASE_NAME.fullmatch("preloop_ci_1_1_2_x")


def test_ephemeral_postgres_uses_disk_for_bulk_test_data(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Use the image's disk-backed PGDATA volume for bulk fixtures and WAL."""
    calls: list[list[str]] = []
    monkeypatch.setenv("PRELOOP_CI_POSTGRES_TMPFS", "true")
    monkeypatch.setattr(
        ci_postgres.subprocess, "run", lambda args, **_: calls.append(args)
    )
    ci_postgres._start_ephemeral_server(
        "test_user", "test_password", 15433, "preloop-ci-1-1-1"
    )
    assert "--tmpfs" not in calls[1]
    assert "127.0.0.1:15433:5432" in calls[1]


JOB_DATABASE = "preloop_ci_15_1_3"


@pytest.fixture
def service_job(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """A prepared job whose server is its own service container."""
    monkeypatch.setenv("PRELOOP_CI_POSTGRES_CONTAINER", "svc")
    marker = tmp_path / "preloop-ci-postgres.json"
    marker.write_text(
        json.dumps(
            {
                "database": JOB_DATABASE,
                "host": "127.0.0.1",
                "port": 5432,
                "user": "test_user",
                "maintenance_db": "postgres",
                "container": None,
            }
        ),
        encoding="utf-8",
    )
    return marker


def _fake_docker(
    monkeypatch: pytest.MonkeyPatch, fail: str | None = None
) -> list[list[str]]:
    """Record docker commands; fail the first one that contains ``fail``."""
    calls: list[list[str]] = []

    def run(args: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(list(args))
        if args[1] == "cp" and args[2].startswith("svc:"):
            Path(args[3]).write_bytes(b"dump")
        code = 1 if fail is not None and fail in args else 0
        return subprocess.CompletedProcess(args, code, "", "boom" if code else "")

    monkeypatch.setattr(ci_postgres.subprocess, "run", run)
    return calls


def test_schema_dump_comes_from_the_servers_own_client(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, service_job: Path
) -> None:
    calls = _fake_docker(monkeypatch)
    dump = tmp_path / "schema.dump"
    monkeypatch.setenv("PRELOOP_CI_SCHEMA_DUMP", str(dump))

    assert ci_postgres.main(["ci_postgres.py", "dump-schema"]) == 0

    assert calls[0][:4] == ["docker", "exec", "svc", "pg_dump"]
    assert calls[0][-1] == JOB_DATABASE
    assert dump.read_bytes() == b"dump"


def test_shard_loads_the_dump_and_reports_the_schema_ready(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, service_job: Path
) -> None:
    calls = _fake_docker(monkeypatch)
    dump = tmp_path / "schema.dump"
    dump.write_bytes(b"dump")
    output = tmp_path / "output"
    monkeypatch.setenv("PRELOOP_CI_SCHEMA_DUMP", str(dump))
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))

    assert ci_postgres.main(["ci_postgres.py", "restore-template"]) == 0

    assert calls[0] == ["docker", "cp", str(dump), "svc:/tmp/preloop-schema.dump"]
    assert calls[1][:4] == ["docker", "exec", "svc", "pg_restore"]
    assert "--exit-on-error" in calls[1]
    assert output.read_text(encoding="utf-8") == "hit=true\n"


def test_failed_load_leaves_an_empty_database_to_migrate(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, service_job: Path
) -> None:
    """Half a schema would make the migrations fail on existing tables."""
    _fake_docker(monkeypatch, fail="pg_restore")
    dump = tmp_path / "schema.dump"
    dump.write_bytes(b"dump")
    connection = _Connection({JOB_DATABASE})

    assert not ci_postgres.load_schema(dump, opener=lambda *_a: connection)

    statements = [sql for sql, _ in connection.cursor_impl.statements]
    dropped = statements.index(f"DROP DATABASE IF EXISTS {JOB_DATABASE}")
    assert dropped < statements.index(f"CREATE DATABASE {JOB_DATABASE}")
    assert connection.databases == {JOB_DATABASE}
    assert connection.closed


@pytest.mark.parametrize("configured", [True, False])
def test_missing_dump_falls_back_to_migrating(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    service_job: Path,
    configured: bool,
) -> None:
    calls = _fake_docker(monkeypatch)
    if configured:
        monkeypatch.setenv("PRELOOP_CI_SCHEMA_DUMP", str(tmp_path / "absent"))
    assert not ci_postgres.restore_template(opener=lambda *_a: pytest.fail("opened"))
    assert not ci_postgres.save_template(opener=lambda *_a: pytest.fail("opened"))
    assert calls == []


def test_drop_leaves_a_service_container_to_github(service_job: Path) -> None:
    ci_postgres.drop(opener=lambda *_a: pytest.fail("opened"))
    assert not service_job.exists()


@pytest.mark.parametrize("throwaway", [True, False])
def test_only_a_service_container_stops_syncing_to_disk(
    monkeypatch: pytest.MonkeyPatch, throwaway: bool
) -> None:
    """A persistent server may hold data that has to survive a crash."""
    monkeypatch.setenv("GITHUB_RUN_ID", "15")
    monkeypatch.setenv("PRELOOP_CI_SHARD", "3")
    if throwaway:
        monkeypatch.setenv("PRELOOP_CI_POSTGRES_CONTAINER", "svc")
    connection = _Connection(set())
    ci_postgres.prepare(opener=lambda *_a: connection)
    statements = [sql for sql, _ in connection.cursor_impl.statements]
    assert ("ALTER SYSTEM SET fsync = off" in statements) is throwaway


def test_publish_hands_the_container_to_later_steps(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    env_file = tmp_path / "github.env"
    monkeypatch.setenv("GITHUB_ENV", str(env_file))
    monkeypatch.setenv("PRELOOP_CI_POSTGRES_CONTAINER", "svc")
    ci_postgres.publish("postgresql://x")
    assert "PRELOOP_CI_POSTGRES_CONTAINER=svc" in env_file.read_text().splitlines()


def test_drop_removes_a_fallback_server_beside_a_service_container(
    monkeypatch: pytest.MonkeyPatch, service_job: Path
) -> None:
    """``prepare`` starts its own server when the service cannot be reached."""
    marker = json.loads(service_job.read_text())
    service_job.write_text(json.dumps({**marker, "container": "fallback"}))
    calls = _fake_docker(monkeypatch)
    ci_postgres.drop(opener=lambda *_a: _Connection({JOB_DATABASE}))
    assert calls == [["docker", "rm", "-f", "fallback"]]


def test_schema_key_changes_with_the_seeded_flow_presets(tmp_path: Path) -> None:
    """``init_db.py`` seeds these; a stale key would test the old presets."""

    def commit(text: str) -> str:
        preset = tmp_path / "backend/presets/001.yaml"
        preset.parent.mkdir(parents=True, exist_ok=True)
        preset.write_text(text)
        for args in (["add", "."], ["commit", "-qm", "x", "--no-verify"]):
            identity = ["-c", "user.name=t", "-c", "user.email=t@example.com"]
            subprocess.run(["git", *identity, *args], cwd=tmp_path, check=True)
        return ci_postgres.template_name(tmp_path, {})

    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    assert commit("a: 1") != commit("a: 2")
    assert ci_postgres.template_name(tmp_path, {}) != ci_postgres.template_name(
        tmp_path, {"PRELOOP_PRESETS_PATH": "/other"}
    )

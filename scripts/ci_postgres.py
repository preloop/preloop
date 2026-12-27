#!/usr/bin/env python
"""Create one database in a Postgres that is already running, or start one.

GitHub-hosted runners have no Postgres until this step. Self-hosted runners
may already be listening on 127.0.0.1:5432. A reachable server is reused:
this process creates and later drops only the job database. A refused
connection starts ``pgvector/pgvector:pg16`` bound to 127.0.0.1:5432, and
the drop command removes that container. A server that answers and then
rejects ``test_user`` is left alone.

The disposable container keeps PGDATA on the image's disk-backed volume.
Bulk fixtures and the WAL from all worker databases can exceed a tmpfs cap.

The runner setup and the manual check are documented in
``.github/self-hosted-runners.md``.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote_plus

_CI_DATABASE_NAME = re.compile(r"^preloop_ci_[0-9]+_[0-9]+_[0-9]+(_gw[0-9]+)?$")

POSTGRES_IMAGE = "pgvector/pgvector:pg16"
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 5432
# Ephemeral fallbacks avoid 5432, which is the persistent server. One port
# per shard so two jobs on one VM do not bind the same address.
EPHEMERAL_PORT_BASE = 15432
DEFAULT_USER = "test_user"
DEFAULT_PASSWORD = "test_password"
DEFAULT_MAINTENANCE_DB = "postgres"
CONNECT_TIMEOUT_SECONDS = 3
START_TIMEOUT_SECONDS = 60
STALE_DATABASE_TTL_SECONDS = 6 * 60 * 60

Connect = Callable[[str, int, str, str, str], Any]


class PostgresUnavailableError(Exception):
    """Nothing accepted a connection at the configured host and port."""


class PostgresRejectedError(Exception):
    """A server is listening, and it refused the configured role."""


def job_database_name(run_id: str, attempt: str, shard: str) -> str:
    """Return the database name for one CI job.

    Args:
        run_id: ``GITHUB_RUN_ID``. Digits only.
        attempt: ``GITHUB_RUN_ATTEMPT``. Digits only.
        shard: Pytest-split group. Digits only.

    Returns:
        A Postgres identifier, at most 63 characters.

    Raises:
        ValueError: A component is empty or not decimal digits.
    """
    for label, value in (
        ("GITHUB_RUN_ID", run_id),
        ("GITHUB_RUN_ATTEMPT", attempt),
        ("PRELOOP_CI_SHARD", shard),
    ):
        if not value.isdigit():
            raise ValueError(f"{label} must be decimal digits, got {value!r}")
    name = f"preloop_ci_{run_id}_{attempt}_{shard}"
    if len(name) > 63:
        raise ValueError(f"database name {name!r} exceeds 63 characters")
    return name


def ephemeral_container_name(run_id: str, attempt: str, shard: str) -> str:
    """Return a Docker name that belongs to one job and no other."""
    job_database_name(run_id, attempt, shard)
    return f"preloop-ci-{run_id}-{attempt}-{shard}"


def ephemeral_host_port(shard: str, listen_port: int) -> int:
    """Return the host port for a server this job starts.

    The default listen port stays reserved for a persistent server. Each
    shard gets its own fallback port so two jobs on one machine do not
    bind the same address or delete each other's container. An explicit
    ``PRELOOP_CI_POSTGRES_PORT`` is that one server, so the fallback uses
    it unchanged.
    """
    if listen_port != DEFAULT_PORT:
        return listen_port
    if not shard.isdigit():
        raise ValueError(f"PRELOOP_CI_SHARD must be decimal digits, got {shard!r}")
    return EPHEMERAL_PORT_BASE + int(shard)


def database_url(user: str, host: str, port: int, name: str) -> str:
    """Build a SQLAlchemy URL for one database on the CI server.

    The password stays in ``PGPASSWORD``. A URL that contains it is a second
    copy of the credential in the log and in ``GITHUB_ENV``.
    """
    return f"postgresql://{quote_plus(user)}@{host}:{port}/{name}"


def _is_rejection(exc: BaseException) -> bool:
    text = str(exc).lower()
    return (
        "authentication failed" in text
        or "password authentication failed" in text
        or ("role" in text and "does not exist" in text)
    )


def connect(host: str, port: int, user: str, password: str, dbname: str) -> Any:
    """Open an autocommit connection, or raise a classified error.

    Raises:
        PostgresRejectedError: The server rejected the role or password.
        PostgresUnavailableError: No server accepted the TCP connection.
    """
    try:
        import psycopg2
    except ImportError:
        import psycopg as psycopg2  # type: ignore[no-redef]

    try:
        connection = psycopg2.connect(
            host=host,
            port=port,
            user=user,
            password=password,
            dbname=dbname,
            connect_timeout=CONNECT_TIMEOUT_SECONDS,
        )
    except Exception as exc:
        if _is_rejection(exc):
            raise PostgresRejectedError(str(exc)) from exc
        raise PostgresUnavailableError(str(exc)) from exc
    connection.autocommit = True
    return connection


def _marker_path() -> Path:
    root = os.environ.get("RUNNER_TEMP") or os.environ.get("TMPDIR") or "/tmp"
    return Path(root) / "preloop-ci-postgres.json"


def _write_marker(payload: dict[str, Any]) -> None:
    path = _marker_path()
    path.write_text(json.dumps(payload), encoding="utf-8")


def _read_marker() -> dict[str, Any] | None:
    path = _marker_path()
    if not path.is_file():
        return None
    loaded = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(loaded, dict):
        raise ValueError(f"Postgres marker {path} is not an object")
    return loaded


def publish(url: str) -> None:
    """Expose the job URL to later steps and to a local shell.

    Appends to the file named by ``GITHUB_ENV``, so every later step of the
    job inherits the URLs. Only ``main`` calls this: ``prepare`` used as a
    library (tests) must not reach the runner's environment file.

    Args:
        url: The job database URL.
    """
    print(f"DATABASE_URL={url}")
    github_env = os.environ.get("GITHUB_ENV")
    if not github_env:
        return
    with open(github_env, "a", encoding="utf-8") as handle:
        for name in (
            "DATABASE_URL",
            "FLOW_FEEDBACK_TEST_DATABASE_URL",
            "CHAT_TEST_DATABASE_URL",
        ):
            handle.write(f"{name}={url}\n")
        if container := service_container():
            # The job context is only readable in steps; later steps need it.
            handle.write(f"PRELOOP_CI_POSTGRES_CONTAINER={container}\n")


def _ensure_database(connection: Any, name: str) -> None:
    with connection.cursor() as cursor:
        cursor.execute("SELECT 1 FROM pg_database WHERE datname = %s", (name,))
        if cursor.fetchone() is not None:
            print(f"database {name} already exists")
            return
        # Identifiers cannot be bound parameters. job_database_name() only
        # returns [a-z0-9_], so this interpolation stays inside that set.
        cursor.execute(f"CREATE DATABASE {name}")
    print(f"created database {name}")


def _start_ephemeral_server(
    user: str, password: str, port: int, container: str
) -> None:
    """Start pgvector on localhost. Remove only this job's container name."""
    subprocess.run(
        ["docker", "rm", "-f", container],
        check=False,
        capture_output=True,
        text=True,
    )
    subprocess.run(
        [
            "docker",
            "run",
            "-d",
            "--name",
            container,
            "-p",
            f"127.0.0.1:{port}:5432",
            "-e",
            "POSTGRES_USER",
            "-e",
            "POSTGRES_PASSWORD",
            "-e",
            "POSTGRES_DB",
            POSTGRES_IMAGE,
        ],
        check=True,
        text=True,
        env={
            **os.environ,
            "POSTGRES_USER": user,
            "POSTGRES_PASSWORD": password,
            "POSTGRES_DB": "postgres",
        },
    )
    print(f"started {POSTGRES_IMAGE} as {container} on 127.0.0.1:{port}")


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _sweep_stale_databases(connection: Any, keep: str) -> None:
    """Drop ``preloop_ci_*`` databases older than the TTL.

    A cancelled job may never reach its drop step. ``pg_database`` has no
    creation time; the data directory's ``PG_VERSION`` mtime is the age.
    Failures are logged. A sweep must not stop the job that is starting.
    """
    try:
        with connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT d.datname,
                       (pg_stat_file('base/' || d.oid || '/PG_VERSION')).modification
                FROM pg_database d
                WHERE d.datname LIKE 'preloop_ci_%'
                  AND d.datname <> %s
                """,
                (keep,),
            )
            rows = cursor.fetchall()
    except Exception as exc:
        print(f"skipping stale database sweep: {exc}", file=sys.stderr)
        return
    cutoff = datetime.now(timezone.utc) - timedelta(seconds=STALE_DATABASE_TTL_SECONDS)
    for datname, modified in rows:
        if datname == keep:
            continue
        if not isinstance(datname, str) or _CI_DATABASE_NAME.fullmatch(datname) is None:
            continue
        if not isinstance(modified, datetime) or _as_utc(modified) >= cutoff:
            continue
        try:
            _drop_database(connection, datname)
        except Exception as exc:
            print(f"could not drop stale database {datname}: {exc}", file=sys.stderr)


def _skip_disk_syncs(connection: Any) -> None:
    """Stop a throwaway server from waiting for the disk.

    Nothing in a service container outlives its job, so a crash has nothing to
    recover. All three settings take effect on a reload (``pg_settings.context``
    is ``sighup`` or ``user``). Failures are logged: the server only stays slower.
    """
    try:
        with connection.cursor() as cursor:
            for setting in ("fsync", "synchronous_commit", "full_page_writes"):
                cursor.execute(f"ALTER SYSTEM SET {setting} = off")
            cursor.execute("SELECT pg_reload_conf()")
    except Exception as exc:
        print(f"could not turn off disk syncs: {exc}", file=sys.stderr)


def prepare(
    *,
    opener: Connect = connect,
    start_server: Callable[[str, str, int, str], None] = _start_ephemeral_server,
) -> str:
    """Reuse a listening Postgres, or start one, then create the job database.

    Does not export anything: ``main`` publishes the returned URL.

    Returns:
        The job database URL.

    Raises:
        PostgresRejectedError: A server is up and will not accept the CI role.
        PostgresUnavailableError: No server could be started or reached.
        ValueError: The run id, attempt, or shard is not numeric.
    """
    host = os.environ.get("PRELOOP_CI_POSTGRES_HOST", DEFAULT_HOST)
    listen_port = int(os.environ.get("PRELOOP_CI_POSTGRES_PORT", str(DEFAULT_PORT)))
    user = os.environ.get("PRELOOP_CI_POSTGRES_USER", DEFAULT_USER)
    password = os.environ.get("PRELOOP_CI_POSTGRES_PASSWORD", DEFAULT_PASSWORD)
    maintenance = os.environ.get("PRELOOP_CI_MAINTENANCE_DB", DEFAULT_MAINTENANCE_DB)
    run_id = os.environ.get("GITHUB_RUN_ID", "")
    attempt = os.environ.get("GITHUB_RUN_ATTEMPT", "1")
    shard = os.environ.get("PRELOOP_CI_SHARD", "")
    name = job_database_name(run_id, attempt, shard)
    container_name = ephemeral_container_name(run_id, attempt, shard)
    port = listen_port
    started = False
    try:
        connection = opener(host, listen_port, user, password, maintenance)
    except PostgresRejectedError:
        raise
    except PostgresUnavailableError:
        port = ephemeral_host_port(shard, listen_port)
        print(
            f"no Postgres at {host}:{listen_port}; starting {POSTGRES_IMAGE} "
            f"on 127.0.0.1:{port}",
            file=sys.stderr,
        )
        start_server(user, password, port, container_name)
        started = True
        deadline = time.monotonic() + START_TIMEOUT_SECONDS
        connection = None
        last_error: Exception | None = None
        while time.monotonic() < deadline:
            try:
                connection = opener(host, port, user, password, maintenance)
                break
            except PostgresUnavailableError as exc:
                last_error = exc
                time.sleep(1)
        if connection is None:
            raise PostgresUnavailableError(
                f"{POSTGRES_IMAGE} did not accept connections: {last_error}"
            )
    else:
        print(f"reusing Postgres at {host}:{listen_port}")
        if service_container():
            _skip_disk_syncs(connection)
        else:
            _sweep_stale_databases(connection, name)

    try:
        _ensure_database(connection, name)
    finally:
        connection.close()

    url = database_url(user, host, port, name)
    _write_marker(
        {
            "database": name,
            "host": host,
            "port": port,
            "user": user,
            "maintenance_db": maintenance,
            "container": container_name if started else None,
        }
    )
    return url


def _drop_database(connection: Any, name: str) -> None:
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = %s",
            (name,),
        )
        cursor.execute(f"DROP DATABASE IF EXISTS {name}")
    print(f"dropped database {name}")


def worker_database_name(name: str, worker: int) -> str:
    """Return the database used by pytest-xdist worker ``gw<worker>``."""
    return f"{name}_gw{worker}"


def clone_worker_databases(workers: int, *, opener: Connect = connect) -> list[str]:
    """Copy the initialised job database once per pytest-xdist worker.

    Workers share nothing: each gets ``<job db>_gw<N>`` created from the job
    database as a template, so committed rows in one worker are invisible to
    the others. Call after the schema is initialised and while nothing is
    connected to the job database. ``drop`` removes the clones.

    Args:
        workers: Number of xdist workers.
        opener: Connection factory, replaced in tests.

    Returns:
        The clone database names.

    Raises:
        ValueError: No ``prepare`` marker exists, or ``workers`` is below one.
    """
    if workers < 1:
        raise ValueError("workers must be at least one")
    marker = _read_marker()
    if marker is None:
        raise ValueError("run ci_postgres.py prepare before cloning databases")
    name = str(marker["database"])
    password = os.environ.get("PRELOOP_CI_POSTGRES_PASSWORD", DEFAULT_PASSWORD)
    connection = opener(
        str(marker["host"]),
        int(marker["port"]),
        str(marker["user"]),
        password,
        str(marker["maintenance_db"]),
    )
    clones = [worker_database_name(name, index) for index in range(workers)]
    try:
        with connection.cursor() as cursor:
            for clone in clones:
                if _CI_DATABASE_NAME.fullmatch(clone) is None:
                    raise ValueError(f"unexpected clone name {clone!r}")
                cursor.execute(f"DROP DATABASE IF EXISTS {clone}")
                cursor.execute(f"CREATE DATABASE {clone} TEMPLATE {name}")
    finally:
        connection.close()
    marker["workers"] = workers
    _write_marker(marker)
    print(f"cloned {name} for {workers} workers")
    return clones


def drop(*, opener: Connect = connect) -> None:
    """Drop the job database. Stop the container only if this job started it."""
    marker = _read_marker()
    if marker is None:
        print("no CI Postgres marker; nothing to drop")
        return
    if service_container() and not marker.get("container"):
        # GitHub deletes the whole server next. Dropping each worker database
        # first took a median of 23 s per shard.
        print("the service container is deleted with this job; nothing to drop")
        _marker_path().unlink(missing_ok=True)
        return
    name = str(marker["database"])
    host = str(marker["host"])
    port = int(marker["port"])
    user = str(marker["user"])
    password = os.environ.get("PRELOOP_CI_POSTGRES_PASSWORD", DEFAULT_PASSWORD)
    maintenance = str(marker["maintenance_db"])
    connection = opener(host, port, user, password, maintenance)
    try:
        for index in range(int(marker.get("workers", 0))):
            _drop_database(connection, worker_database_name(name, index))
        _drop_database(connection, name)
    finally:
        connection.close()
    container = marker.get("container")
    if container:
        subprocess.run(
            ["docker", "rm", "-f", str(container)],
            check=False,
            capture_output=True,
            text=True,
        )
        print(f"removed container {container}")
    _marker_path().unlink(missing_ok=True)


# An initialised schema is reused in one of two ways, so that shards do not each
# run every migration (about 140 s per shard).
#
# A persistent server keeps it as a template database, keyed by everything
# ``init_db.py`` reads. A service container is deleted with its job, so a
# template saved there is never seen again. Those jobs name their container in
# ``PRELOOP_CI_POSTGRES_CONTAINER`` and load the dump that one job made for the
# whole run (``PRELOOP_CI_SCHEMA_DUMP``).
_TEMPLATE_NAME = re.compile(r"^preloop_tpl_[0-9a-f]{16}$")
TEMPLATE_TTL_SECONDS = 6 * 60 * 60
TEMPLATE_INPUTS = (
    "backend/preloop",
    "backend/presets",
    "scripts",
    "plans.yaml",
    "requirements",
    ".github/requirements",
    "pyproject.toml",
)
TEMPLATE_ENV = (
    "PRELOOP_PRESETS_PATH",
    "OPENAI_API_KEY",
    "EMBEDDING_PROVIDER",
    "EMBEDDING_MODEL_NAME",
    "EMBEDDING_DIMENSIONS",
    "EMBEDDING_VERSION",
    "AI_PROVIDER",
    "AI_MODEL_NAME",
    "AI_API_URL",
    "AI_MODEL_VERSION",
)


def template_name(root: Path | None = None, env: dict[str, str] | None = None) -> str:
    """Name the template database for this checkout's schema inputs.

    Args:
        root: Repository root (defaults to this script's repository).
        env: Environment used by ``init_db.py`` (defaults to ``os.environ``).

    Returns:
        ``preloop_tpl_`` plus 16 hex digits of a hash over the git tree of
        every ``init_db.py`` input and the environment it reads.
    """
    root = root or Path(__file__).resolve().parents[1]
    env = dict(os.environ) if env is None else env
    listing = subprocess.run(
        ["git", "ls-tree", "-r", "HEAD", "--", *TEMPLATE_INPUTS],
        cwd=root,
        check=True,
        capture_output=True,
    ).stdout
    digest = hashlib.sha256(listing)
    for key in TEMPLATE_ENV:
        digest.update(f"\0{key}={env.get(key, '')}".encode())
    return f"preloop_tpl_{digest.hexdigest()[:16]}"


def _write_output(key: str, value: str) -> None:
    line = f"{key}={value}\n"
    print(line, end="")
    output = os.environ.get("GITHUB_OUTPUT")
    if output:
        with open(output, "a", encoding="utf-8") as handle:
            handle.write(line)


def _marker_connection(opener: Connect) -> tuple[dict[str, Any], Any] | None:
    """Connect to the maintenance database of a reused (persistent) server."""
    marker = _read_marker()
    if marker is None or marker.get("container"):
        # A server this job started dies with the job: nothing to reuse.
        return None
    password = os.environ.get("PRELOOP_CI_POSTGRES_PASSWORD", DEFAULT_PASSWORD)
    connection = opener(
        str(marker["host"]),
        int(marker["port"]),
        str(marker["user"]),
        password,
        str(marker["maintenance_db"]),
    )
    return marker, connection


def _sweep_stale_templates(connection: Any, keep: str) -> None:
    """Drop template databases older than the TTL; failures are logged."""
    try:
        with connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT d.datname,
                       (pg_stat_file('base/' || d.oid || '/PG_VERSION')).modification
                FROM pg_database d
                WHERE d.datname LIKE 'preloop_tpl_%%'
                  AND d.datname <> %s
                """,
                (keep,),
            )
            rows = cursor.fetchall()
    except Exception as exc:
        print(f"skipping stale template sweep: {exc}", file=sys.stderr)
        return
    cutoff = datetime.now(timezone.utc) - timedelta(seconds=TEMPLATE_TTL_SECONDS)
    for datname, modified in rows:
        if not isinstance(datname, str) or _TEMPLATE_NAME.fullmatch(datname) is None:
            continue
        if not isinstance(modified, datetime) or _as_utc(modified) >= cutoff:
            continue
        try:
            with connection.cursor() as cursor:
                cursor.execute(f"ALTER DATABASE {datname} WITH IS_TEMPLATE false")
            _drop_database(connection, datname)
        except Exception as exc:
            print(f"could not drop stale template {datname}: {exc}", file=sys.stderr)


def service_container() -> str | None:
    """Return the id of the job's own service container, if it uses one."""
    return os.environ.get("PRELOOP_CI_POSTGRES_CONTAINER") or None


def _docker(*args: str) -> None:
    """Run one docker command and raise with its error output on failure."""
    done = subprocess.run(
        ["docker", *args], check=False, capture_output=True, text=True
    )
    if done.returncode:
        raise RuntimeError(f"docker {args[0]} failed: {done.stderr.strip()[-2000:]}")


def dump_schema(path: Path) -> None:
    """Dump the initialised job database for the shards of this run.

    The server's own ``pg_dump`` is used, so the runner needs no client tools
    and the versions always match.

    Raises:
        ValueError: No job database or no service container is set.
        RuntimeError: Docker or ``pg_dump`` failed.
    """
    marker, container = _read_marker(), service_container()
    if marker is None or container is None:
        raise ValueError("dump-schema needs a prepared database in a service container")
    inside = "/tmp/preloop-schema.dump"
    _docker(
        *("exec", container, "pg_dump", "-U", str(marker["user"]), "-Fc"),
        *("--no-owner", "-f", inside, str(marker["database"])),
    )
    _docker("cp", f"{container}:{inside}", str(path))
    print(f"dumped {marker['database']} ({path.stat().st_size} bytes)")


def load_schema(path: Path, *, opener: Connect = connect) -> bool:
    """Fill the empty job database from the run's dump.

    A failed restore can leave half a schema behind, so the database is then
    recreated empty and the caller migrates as before.

    Returns:
        Whether the job database now holds the initialised schema.
    """
    marker, container = _read_marker(), service_container()
    if marker is None or container is None:
        return False
    if not path.is_file():
        print(f"no schema dump at {path}")
        return False
    job, user = str(marker["database"]), str(marker["user"])
    inside = "/tmp/preloop-schema.dump"
    try:
        _docker("cp", str(path), f"{container}:{inside}")
        _docker(
            *("exec", container, "pg_restore", "-U", user, "-d", job),
            *("--no-owner", "--exit-on-error", "-j", "4", inside),
        )
    except (OSError, RuntimeError) as exc:
        print(f"schema dump not loaded, migrating instead: {exc}", file=sys.stderr)
        password = os.environ.get("PRELOOP_CI_POSTGRES_PASSWORD", DEFAULT_PASSWORD)
        connection = opener(
            str(marker["host"]),
            int(marker["port"]),
            user,
            password,
            str(marker["maintenance_db"]),
        )
        try:
            _drop_database(connection, job)
            _ensure_database(connection, job)
        finally:
            connection.close()
        return False
    print(f"loaded {job} from {path}")
    return True


def restore_template(*, opener: Connect = connect, name: str | None = None) -> bool:
    """Replace the empty job database with a copy of a finished template.

    A template counts only once ``save_template`` marked it ``IS_TEMPLATE``,
    so a copy still in progress is never used. Any failure leaves (or
    recreates) the empty job database and reports a miss, and the caller
    runs ``init_db.py``.

    Returns:
        Whether the job database now holds the initialised schema.
    """
    if service_container():
        dump = os.environ.get("PRELOOP_CI_SCHEMA_DUMP")
        return bool(dump) and load_schema(Path(dump), opener=opener)
    opened = _marker_connection(opener)
    if opened is None:
        return False
    marker, connection = opened
    job = str(marker["database"])
    try:
        template = name or template_name()
        _sweep_stale_templates(connection, template)
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT 1 FROM pg_database WHERE datname = %s AND datistemplate",
                (template,),
            )
            if cursor.fetchone() is None:
                print(f"no template {template} on this server")
                return False
        try:
            _drop_database(connection, job)
            with connection.cursor() as cursor:
                cursor.execute(f"CREATE DATABASE {job} TEMPLATE {template}")
        except Exception as exc:
            print(f"template copy failed, migrating instead: {exc}", file=sys.stderr)
            _ensure_database(connection, job)
            return False
        print(f"restored {job} from template {template}")
        return True
    finally:
        connection.close()


def save_template(*, opener: Connect = connect, name: str | None = None) -> bool:
    """Copy the freshly initialised job database into a reusable template.

    Returns:
        Whether a template was written; a concurrent writer winning the race
        or any other failure only logs.
    """
    if service_container():
        # Deleted with the job: nothing could read the template.
        return False
    opened = _marker_connection(opener)
    if opened is None:
        return False
    marker, connection = opened
    job = str(marker["database"])
    try:
        template = name or template_name()
        try:
            with connection.cursor() as cursor:
                cursor.execute(f"CREATE DATABASE {template} TEMPLATE {job}")
                cursor.execute(f"ALTER DATABASE {template} WITH IS_TEMPLATE true")
        except Exception as exc:
            print(f"template {template} not saved: {exc}", file=sys.stderr)
            return False
        print(f"saved template {template}")
        return True
    finally:
        connection.close()


def main(argv: list[str]) -> int:
    """Run one of the commands listed in ``commands``."""
    commands = {
        *("prepare", "drop", "restore-template", "save-template"),
        *("schema-key", "dump-schema"),
    }
    if len(argv) != 2 or argv[1] not in commands:
        print("usage: ci_postgres.py " + "|".join(sorted(commands)), file=sys.stderr)
        return 2
    if argv[1] in {"restore-template", "save-template"}:
        # Templates are an optimisation: never fail the job over one.
        try:
            if argv[1] == "restore-template":
                _write_output("hit", str(restore_template()).lower())
            else:
                save_template()
        except Exception as exc:
            print(f"template step skipped: {exc}", file=sys.stderr)
            if argv[1] == "restore-template":
                _write_output("hit", "false")
        return 0
    try:
        if argv[1] == "prepare":
            publish(prepare())
        elif argv[1] == "schema-key":
            _write_output("key", template_name())
        elif argv[1] == "dump-schema":
            dump_schema(Path(os.environ["PRELOOP_CI_SCHEMA_DUMP"]))
        else:
            drop()
    except (PostgresRejectedError, PostgresUnavailableError, ValueError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        print("See .github/self-hosted-runners.md", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))

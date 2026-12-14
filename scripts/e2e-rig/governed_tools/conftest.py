"""Manage only the API process started by this run."""

import os
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import httpx
import pytest


@pytest.fixture(scope="session", autouse=True)
def restart_api() -> Iterator[Callable[[], None]]:
    """Provide a real process restart, or a test deployment's restart hook."""
    directory = os.getenv("JOURNEY_TMP")
    if not directory:

        def external() -> None:
            """The hook must return after the replacement is healthy."""
            subprocess.run([os.environ["JOURNEY_RESTART"]], check=True, timeout=180)

        yield external
        return

    process: subprocess.Popen[bytes] | None = None

    def stop() -> None:
        """Wait for termination before allowing another listener."""
        if process and process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=45)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
                raise

    def start() -> None:
        """Start the checkout's native API and wait for liveness."""
        nonlocal process
        stop()
        with (Path(directory) / "api.log").open("ab") as log:
            process = subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "preloop.server",
                    "--host",
                    "127.0.0.1",
                    "--port",
                    "18439",
                ],
                stdout=log,
                stderr=subprocess.STDOUT,
            )
        with httpx.Client(timeout=2) as client:
            for _ in range(240):
                if process.poll() is not None:
                    pytest.fail("Native API exited during startup")
                try:
                    if client.get(
                        os.environ["JOURNEY_API"] + "/api/v1/health"
                    ).is_success:
                        return
                except httpx.TransportError:
                    pass
                time.sleep(0.5)
        pytest.fail("Native API failed its health check")

    try:
        start()
        yield start
    finally:
        stop()

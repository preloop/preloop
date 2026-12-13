"""Verify the server's planned-shutdown contract over a real HTTP connection."""

from __future__ import annotations

import multiprocessing
import os
import signal
import socket
import time
from collections.abc import Iterator
from http.client import HTTPConnection
from multiprocessing.connection import Connection
from typing import Any
from unittest.mock import patch

import pytest


def _serve_stream(listener: socket.socket, control: Connection) -> None:
    """Run the actual HTTP server with a gated synthetic gateway response."""
    import uvicorn
    from fastapi import FastAPI

    from preloop import server
    from preloop.services.gateway_streaming import GatewayStreamingResponse

    def chunks() -> Iterator[bytes]:
        yield b"data: started\n\n"
        # Keep the upstream open until the test observes the listener close.
        if control.poll(15) and control.recv() == "finish":
            yield b"data: [DONE]\n\n"

    def create_app() -> FastAPI:
        app = FastAPI()

        @app.get("/stream")
        def stream() -> GatewayStreamingResponse:
            return GatewayStreamingResponse(
                chunks(),
                media_type="text/event-stream",
                on_complete=lambda: control.send("recorded"),
            )

        return app

    def run(app: str, **kwargs: Any) -> None:
        # Keep production Uvicorn settings. Supply a prebound ephemeral port
        # and a self-contained route so the test needs no model or database.
        assert app == "preloop.api.app:create_app"
        uvicorn.Server(uvicorn.Config(create_app, **kwargs)).run(sockets=[listener])

    with patch.object(server.uvicorn, "run", run):
        server.start_server(debug=False, init_test_data=False)


@pytest.mark.skipif(os.name != "posix", reason="Kubernetes sends POSIX SIGTERM")
def test_sigterm_drains_sse_and_records_completion_once() -> None:
    """A rolling replacement must allow a stream already in progress to finish."""
    context = multiprocessing.get_context("spawn")
    control, child = context.Pipe()
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        address = listener.getsockname()
        process = context.Process(target=_serve_stream, args=(listener, child))
        process.start()
    child.close()
    connection = HTTPConnection(*address, timeout=20)
    try:
        connection.request("GET", "/stream")
        response = connection.getresponse()
        assert response.status == 200
        assert response.readline() == b"data: started\n"
        assert response.readline() == b"\n"
        process.terminate()  # SIGTERM on POSIX, the same signal as kubelet.
        deadline = time.monotonic() + 10
        while True:
            try:
                with socket.create_connection(address, timeout=1):
                    pass
            except ConnectionRefusedError:
                break
            assert time.monotonic() < deadline, "Server still accepting requests"
            time.sleep(0.02)

        assert process.is_alive()
        control.send("finish")
        assert response.read() == b"data: [DONE]\n\n"
        assert control.poll(5) and control.recv() == "recorded"
        process.join(10)
        # Uvicorn re-raises SIGTERM after completing graceful shutdown.
        assert process.exitcode in (0, -signal.SIGTERM)
        with pytest.raises(EOFError):
            control.recv()
    finally:
        connection.close()
        control.close()
        if process.is_alive():
            process.kill()
        process.join(5)

"""The fake Preloop instance and the mock Anthropic API in one process.

Run inside a sidecar container that has no network (``--network none``); the
agent container joins its network namespace, so both are reachable at
127.0.0.1 and nothing else is. On SIGTERM the requests the fake instance
received are written as JSON to ``--out``.

Run: python servers.py --tests /tests --mock /mock --out /out/requests.json
"""

from __future__ import annotations

import argparse
import json
import signal
import sys
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import FrameType


def main() -> None:
    """Serve until SIGTERM, then dump the recorded requests."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--tests", type=Path, required=True)
    parser.add_argument("--mock", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--preloop-port", type=int, default=8765)
    parser.add_argument("--mock-port", type=int, default=8080)
    parser.add_argument("--bootstrap", action="store_true")
    args = parser.parse_args()
    sys.path[:0] = [str(args.tests), str(args.mock)]
    from fake_server import FakePreloop  # type: ignore[import-not-found]  # noqa: PLC0415
    from mock_anthropic import Handler  # type: ignore[import-not-found]  # noqa: PLC0415

    fake = FakePreloop()
    fake.defaults()
    if args.bootstrap:
        route = fake.routes["POST /api/v1/claude-org/devices/report"]
        body = json.loads(route.body)
        body["bootstrap"]["action"] = "start"
        route.body = json.dumps(body).encode()
    fake.start(args.preloop_port)
    mock = ThreadingHTTPServer(("127.0.0.1", args.mock_port), Handler)
    mock.daemon_threads = True
    threading.Thread(target=mock.serve_forever, daemon=True).start()
    print("ready", flush=True)

    def dump(_signum: int, _frame: FrameType | None) -> None:
        records = [
            {
                "method": r.method,
                "path": r.path,
                "body": r.body.decode("utf-8", "replace"),
            }
            for r in fake.requests
        ]
        args.out.write_text(json.dumps(records, indent=1))
        sys.exit(0)

    signal.signal(signal.SIGTERM, dump)
    if args.bootstrap:
        while not fake.calls("POST /api/v1/claude-org/devices/status"):
            threading.Event().wait(0.1)
        args.out.with_name("status").touch()
    threading.Event().wait()


if __name__ == "__main__":
    main()

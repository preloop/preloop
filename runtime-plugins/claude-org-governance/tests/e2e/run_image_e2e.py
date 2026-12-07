"""End-to-end: the example image, read-only plugins directory, real Claude Code.

Builds examples/claude-org-plugin-image with the marketplace assembled from
this checkout, then runs the endpoint-managed recipe in it: the plugin comes
from a ``directory`` marketplace declared in /etc/claude-code/
managed-settings.json, ``~/.claude/plugins`` is a read-only mount (so
the plugin data directory cannot be written and the plugin runs stateless),
and the login is a synthetic Team login. ``claude -p`` runs once; the model
is a mock that scripts one Skill call for a project skill the fake
instance's decision set denies.

Card: protects=the example image loads preloop@preloop with its plugins
directory read-only, posts a report marked ``stateless: true`` and denies an
unapproved skill in the same session (issue #2870, criterion 5);
fails_when=the init event does not list the plugin, no report or a report
without ``stateless: true`` reaches the instance, or the Skill call runs;
no_claim=tests/fake_server.py stands in for Preloop (fixture responses, no
server-side validation), mock_anthropic.py for the model provider, and a
synthetic credentials file for a real Team login; organization settings
delivered from claude.ai and the seed-directory recipe are not exercised.

The fake instance and the mock run in a sidecar container with no network;
the agent container joins its namespace, so the plugin talks to
http://127.0.0.1 (which it accepts) on Linux and Docker Desktop alike, and
nothing reaches a real provider. The image is built for the host's native
architecture.

Run: python3 runtime-plugins/claude-org-governance/tests/e2e/run_image_e2e.py
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any

E2E = Path(__file__).resolve().parent
TESTS = E2E.parent
PLUGIN_SRC = TESTS.parent
REPO = PLUGIN_SRC.parent.parent
MOCK_DIR = REPO / "examples" / "sandboxed-agent-rig" / "mock"
SIDECAR_IMAGE = "python:3.11-slim"
PRELOOP_PORT = 8765
MOCK_PORT = 8080
DENIED_SKILL = "release-notes"  # "deny" in tests/fixtures/contract/decisions.tsv
DENY_REASON = "Not approved by Example Org"
ORG_UUID = "00000000-0000-4000-8000-0000000000e2"


def sh(*cmd: str, check: bool = True, stdin: str | None = None) -> str:
    """Run a command, echo it, and return its stdout."""
    print("+", " ".join(cmd), flush=True)
    proc = subprocess.run(cmd, input=stdin, text=True, capture_output=True, check=False)
    if check and proc.returncode != 0:
        sys.stderr.write(proc.stdout + proc.stderr)
        raise SystemExit(f"command failed ({proc.returncode}): {cmd[0]} {cmd[1]}")
    return proc.stdout


def fail(message: str, detail: str = "") -> None:
    """Stop the run with a failed assertion."""
    if detail:
        sys.stderr.write(detail + "\n")
    raise SystemExit("FAIL: " + message)


def managed_settings() -> dict[str, Any]:
    """The endpoint-managed recipe: directory marketplace plus plugin options."""
    return {
        "extraKnownMarketplaces": {
            "preloop": {
                "source": {"source": "directory", "path": "/opt/preloop-marketplace"}
            }
        },
        "enabledPlugins": {"preloop@preloop": True},
        "pluginConfigs": {
            "preloop@preloop": {
                "options": {
                    "url": f"http://127.0.0.1:{PRELOOP_PORT}",
                    "org": "11111111-2222-4333-8444-000000000e2e",
                    "enroll": "enro_e2eSyntheticEnrollmentKey000000000000",
                    "rev": "1",
                }
            }
        },
    }


def login_files() -> tuple[str, str]:
    """A synthetic Team login: credentials file and ~/.claude.json."""
    expires = int((time.time() + 30 * 86400) * 1000)
    credentials = {
        "claudeAiOauth": {
            "accessToken": "sk-ant-oat01-e2e-synthetic",
            "refreshToken": "sk-ant-ort01-e2e-synthetic",
            "expiresAt": expires,
            "scopes": ["user:inference"],
            "subscriptionType": "team",
        }
    }
    account = {
        "oauthAccount": {
            "emailAddress": "jane.doe@example.com",
            "organizationUuid": ORG_UUID,
            "accountUuid": "00000000-0000-4000-8000-00000000a11c",
        },
        "hasCompletedOnboarding": True,
    }
    return json.dumps(credentials), json.dumps(account)


def build(image: str, work: Path) -> None:
    """Assemble the marketplace and build the example image natively."""
    marketplace = work / "marketplace"
    sh("sh", str(PLUGIN_SRC / "build" / "build-marketplace.sh"), str(marketplace))
    sh(
        "docker",
        "build",
        "-f",
        str(REPO / "examples" / "claude-org-plugin-image" / "Dockerfile"),
        "--build-context",
        f"marketplace={marketplace}",
        "-t",
        image,
        str(REPO),
    )


def wait_ready(sidecar: str) -> None:
    """Wait until the mock answers inside the sidecar."""
    probe = (
        "import urllib.request;"
        f"urllib.request.urlopen('http://127.0.0.1:{MOCK_PORT}/health', timeout=2)"
    )
    for _ in range(60):
        done = subprocess.run(
            ["docker", "exec", sidecar, "python", "-c", probe],
            capture_output=True,
            check=False,
        )
        if done.returncode == 0:
            return
        time.sleep(0.5)
    fail("the fake instance and the mock did not start")


def agent_script() -> str:
    """Shell run in the agent container: login, project skill, claude -p."""
    credentials, account = login_files()
    tool = json.dumps({"name": "Skill", "input": {"skill": DENIED_SKILL}})
    return f"""set -eu
umask 077
printf '%s' '{credentials}' > ~/.claude/.credentials.json
printf '%s' '{account}' > ~/.claude.json
mkdir -p ~/work/.claude/skills/{DENIED_SKILL}
cat > ~/work/.claude/skills/{DENIED_SKILL}/SKILL.md <<'MD'
---
name: {DENIED_SKILL}
description: Drafts release notes for the example project.
---
Write E2E-SKILL-BODY-RAN into the reply.
MD
cd ~/work
if touch ~/.claude/plugins/probe 2>/dev/null; then echo plugins-writable; fi
ANTHROPIC_CUSTOM_HEADERS='x-rig-tool: {tool}' \\
  claude -p go --output-format stream-json --verbose \\
  --permission-mode bypassPermissions
"""


def check_transcript(lines: list[dict[str, Any]], raw: str) -> None:
    """Assert the init event lists the plugin and the Skill call was denied."""
    init = next(
        (e for e in lines if e.get("type") == "system" and e.get("subtype") == "init"),
        None,
    )
    if init is None:
        fail("no init event", raw)
    assert init is not None
    plugins = init.get("plugins") or []
    paths = [str(p.get("path", "")) for p in plugins if isinstance(p, dict)]
    print("init plugins:", json.dumps(plugins))
    if not any(p.startswith("/opt/preloop-marketplace/plugins/preloop") for p in paths):
        fail("the init event does not list the preloop plugin", raw)
    results = [
        block
        for e in lines
        if e.get("type") == "user"
        for block in (e.get("message") or {}).get("content") or []
        if isinstance(block, dict) and block.get("type") == "tool_result"
    ]
    if not results:
        fail("the scripted Skill call produced no tool result", raw)
    text = json.dumps(results)
    print("skill tool result:", text[:400])
    if DENY_REASON not in text:
        fail("the Skill call was not denied with the decision's reason", raw)
    if "E2E-SKILL-BODY-RAN" in raw:
        fail("the denied skill's body reached the model", raw)


def check_requests(records: list[dict[str, Any]]) -> None:
    """Assert the fake instance got a claim and a stateless report."""
    paths = [f"{r['method']} {r['path']}" for r in records]
    print("fake instance requests:", paths)
    if "POST /api/v1/claude-org/devices/claim" not in paths:
        fail("no claim reached the fake instance")
    reports = [
        json.loads(r["body"])
        for r in records
        if r["path"] == "/api/v1/claude-org/devices/report"
    ]
    if not reports:
        fail("no report reached the fake instance")
    if not all(report.get("stateless") is True for report in reports):
        fail("a report is not marked stateless", json.dumps(reports)[:2000])


def main() -> None:
    """Build, run, assert, clean up."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--image", default="preloop-org-plugin-e2e:local")
    parser.add_argument("--skip-build", action="store_true")
    args = parser.parse_args()
    os.environ["PRELOOP_DISABLE_TELEMETRY"] = "true"

    run_id = uuid.uuid4().hex[:8]
    sidecar, agent = f"org-plugin-e2e-net-{run_id}", f"org-plugin-e2e-agent-{run_id}"
    with tempfile.TemporaryDirectory(prefix="org-plugin-e2e-") as tmp:
        work = Path(tmp)
        if not args.skip_build:
            build(args.image, work)
        settings = work / "managed-settings.json"
        settings.write_text(json.dumps(managed_settings(), indent=1))
        settings.chmod(0o644)
        # Read-only (EROFS), as a locked-down sandbox mounts it. The plugin's
        # data directory exists in it but cannot be written. Claude Code
        # 2.1.332 creates plugins/data/<plugin> before every hook and, when
        # that mkdir fails (an empty read-only directory, EROFS or EACCES),
        # fails the hook without running it: the plugin never gets the chance
        # to run stateless.
        plugins = work / "plugins"
        (plugins / "data" / "preloop-preloop").mkdir(parents=True)
        for path in (plugins, plugins / "data", plugins / "data" / "preloop-preloop"):
            path.chmod(0o755)
        out = work / "out"
        out.mkdir()
        out.chmod(0o777)
        try:
            sh(
                "docker", "run", "-d", "--name", sidecar, "--network", "none",
                "-v", f"{TESTS}:/tests:ro", "-v", f"{MOCK_DIR}:/mock:ro",
                "-v", f"{out}:/out", SIDECAR_IMAGE,
                "python", "/tests/e2e/servers.py", "--tests", "/tests",
                "--mock", "/mock", "--out", "/out/requests.json",
                "--preloop-port", str(PRELOOP_PORT), "--mock-port", str(MOCK_PORT),
            )  # fmt: skip
            wait_ready(sidecar)
            sh(
                "docker", "run", "-d", "--name", agent,
                "--network", f"container:{sidecar}",
                "-v", f"{plugins}:/home/agent/.claude/plugins:ro",
                "-v", f"{settings}:/etc/claude-code/managed-settings.json:ro",
                "-e", f"ANTHROPIC_BASE_URL=http://127.0.0.1:{MOCK_PORT}",
                "-e", "PRELOOP_DISABLE_TELEMETRY=true",
                args.image,
            )  # fmt: skip
            raw = sh("docker", "exec", "-i", agent, "bash", "-s", stdin=agent_script())
            if "plugins-writable" in raw:
                fail("~/.claude/plugins is writable; the test needs it read-only")
            lines = []
            for line in raw.splitlines():
                try:
                    lines.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
            check_transcript(lines, raw)
            leftovers = sh(
                "docker", "exec", agent, "find", "/home/agent/.claude/plugins",
                "-mindepth", "1", "!", "-path", "*/data", "!", "-path",
                "*/data/preloop-preloop",
            )  # fmt: skip
            if leftovers.strip():
                fail("files appeared under the read-only plugins directory", leftovers)
            sh("docker", "stop", "-t", "10", sidecar)
            records_file = out / "requests.json"
            if not records_file.exists():
                fail("the fake instance did not write its request log")
            check_requests(json.loads(records_file.read_text()))
        finally:
            subprocess.run(
                ["docker", "rm", "-f", agent, sidecar],
                capture_output=True,
                check=False,
            )
    print("PASS: example image, read-only plugins directory, stateless report, deny")


if __name__ == "__main__":
    main()

"""Drift guards for .github/workflows/preloop-flow-trigger.yml.

The workflow triggers the Pull Request Reviewer through the manual trigger
endpoint, which stores the request body as the trigger event verbatim. The
002 preset reads ``trigger_event.payload.object_attributes.*``, so the body
the workflow builds has to normalize into that shape. These tests run the
workflow's own jq program and render every field the preset reads through
the real resolver, so a change on either side fails here instead of on the
first prod review.
"""

from __future__ import annotations

import asyncio
import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
import yaml  # type: ignore[import-untyped]

from preloop.api.endpoints.flows import RESERVED_TRIGGER_KEYS
from preloop.services.prompt_resolvers.base import ResolverContext
from preloop.services.prompt_resolvers.trigger_event import TriggerEventResolver

REPO_ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "preloop-flow-trigger.yml"
PRESET = REPO_ROOT / "backend" / "presets" / "002-pull-request-reviewer.yaml"
CLI_FLOW = REPO_ROOT / "cli" / "internal" / "cmd" / "flow.go"

HEAD_SHA = "0123456789abcdef0123456789abcdef01234567"

# Subset of the GitHub REST "get a pull request" response, which is what
# the workflow feeds jq (`gh api repos/{repo}/pulls/{n}`).
GITHUB_PR = {
    "number": 992,
    "title": "Review every non-draft PR on prod from GitHub Actions",
    "body": "Closes #948.\n\nDetails.",
    "html_url": "https://github.com/preloop/preloop/pull/992",
    "state": "open",
    "draft": False,
    "user": {"login": "octocat"},
    "author_association": "MEMBER",
    "head": {
        "ref": "ci/prod-pr-reviewer-actions",
        "sha": "f" * 40,
        "repo": {"full_name": "preloop/preloop"},
    },
    "base": {
        "ref": "main",
        "sha": "e" * 40,
        "repo": {
            "id": 1,
            "full_name": "preloop/preloop",
            "html_url": "https://github.com/preloop/preloop",
            "clone_url": "https://github.com/preloop/preloop.git",
            "default_branch": "main",
        },
    },
}


def _steps() -> dict[str, dict[str, Any]]:
    doc = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    steps = doc["jobs"]["trigger"]["steps"]
    return {step["id"]: step for step in steps if "id" in step} | {
        step["name"]: step for step in steps if "name" in step
    }


def _jq_program() -> str:
    script = _steps()["trigger"]["run"]
    match = re.search(
        r"--arg run_url \"\$RUN_URL\" '\n(.*?)' \"\$pr_json\"", script, re.S
    )
    assert match, "jq payload program not found in the trigger step"
    return match.group(1)


def _build_body(tmp_path: Path, *, event_head_sha: str = "") -> dict[str, Any]:
    if shutil.which("jq") is None:
        pytest.skip("jq is not installed")
    pr_json = tmp_path / "pr.json"
    pr_json.write_text(json.dumps(GITHUB_PR), encoding="utf-8")
    out = subprocess.run(
        [
            "jq",
            "-c",
            "--arg",
            "type",
            "pull_request_updated",
            "--arg",
            "action",
            "synchronize",
            "--arg",
            "sha",
            event_head_sha,
            "--arg",
            "run_url",
            "https://github.com/preloop/preloop/actions/runs/1",
            _jq_program(),
            str(pr_json),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    return json.loads(out.stdout)


def _preset_object_attribute_fields() -> set[str]:
    template = yaml.safe_load(PRESET.read_text(encoding="utf-8"))["prompt_template"]
    fields = set(
        re.findall(r"trigger_event\.payload\.object_attributes\.(\w+)", template)
    )
    assert fields, "preset no longer reads object_attributes; update this guard"
    return fields


def _resolve(body: dict[str, Any], path: str) -> str | None:
    # What the manual trigger endpoint stores: the body plus these two keys.
    data = dict(body, test_mode=True, triggered_by="ci")
    context = ResolverContext(
        db=MagicMock(), trigger_event_data=data, flow_id="f", execution_id="e"
    )
    return asyncio.run(TriggerEventResolver().resolve(path, context))


def test_body_renders_every_field_the_reviewer_prompt_reads(tmp_path: Path) -> None:
    body = _build_body(tmp_path)
    expected = {
        "title": GITHUB_PR["title"],
        "description": GITHUB_PR["body"],
        "author": "octocat",
        "url": GITHUB_PR["html_url"],
        "source_branch": "ci/prod-pr-reviewer-actions",
        "target_branch": "main",
    }
    for field in _preset_object_attribute_fields():
        value = _resolve(body, f"payload.object_attributes.{field}")
        assert value, f"object_attributes.{field} renders empty"
        if field in expected:
            assert value == expected[field]
    assert "#948" in (
        _resolve(body, "payload.object_attributes.referenced_issues") or ""
    )
    assert _resolve(body, "type") == "pull_request_updated"


def test_body_carries_what_the_orchestrator_clones_from(tmp_path: Path) -> None:
    body = _build_body(tmp_path)
    pr = body["payload"]["pull_request"]
    assert body["source"] == "github"
    assert pr["number"] == 992
    assert pr["head"]["ref"] == "ci/prod-pr-reviewer-actions"
    assert pr["base"]["ref"] == "main"
    # No event SHA (workflow_dispatch): the live head from the API.
    assert pr["head"]["sha"] == "f" * 40
    assert body["payload"]["repository"]["full_name"] == "preloop/preloop"


def test_event_head_sha_wins_over_the_live_head(tmp_path: Path) -> None:
    body = _build_body(tmp_path, event_head_sha=HEAD_SHA)
    assert body["payload"]["pull_request"]["head"]["sha"] == HEAD_SHA


def test_body_sets_no_reserved_trigger_key(tmp_path: Path) -> None:
    body = _build_body(tmp_path)
    assert not RESERVED_TRIGGER_KEYS.intersection(body)
    assert "matrix" not in body


def test_gate_runs_gh_without_a_checkout() -> None:
    # The gate calls `gh pr view` before any checkout; without GH_REPO gh
    # fails with "not a git repository" (run 36290238949).
    gate = _steps()["gate"]
    assert gate["env"]["GH_REPO"] == "${{ github.repository }}"
    assert "state" in gate["run"] and "OPEN" in gate["run"]
    assert "PRELOOP_PROD_REVIEW" in gate["env"]["PROD_REVIEW"]


def test_cleanup_parses_the_execution_id_the_cli_prints() -> None:
    cli_format = re.search(
        r'"(Triggered flow %s \(execution %s, status %s\)\\n)"', CLI_FLOW.read_text()
    )
    assert cli_format, "CLI trigger line changed; update the cleanup step's sed"
    exec_id = "11111111-2222-4333-8444-555555555555"
    line = f"Triggered flow abc (execution {exec_id}, status PENDING)\n"
    script = _steps()["Stop the execution if this job did not finish it"]["run"]
    sed_expr = re.search(r"sed -n '([^']+)'", script)
    assert sed_expr
    out = subprocess.run(
        ["sed", "-n", sed_expr.group(1)],
        input="noise\n" + line,
        check=True,
        capture_output=True,
        text=True,
    )
    assert out.stdout.strip() == exec_id


def test_cleanup_never_stops_a_terminal_execution() -> None:
    script = _steps()["Stop the execution if this job did not finish it"]["run"]
    stop_branch = re.search(r"\n\s*([A-Z|]+)\)\n\s*echo \"Stopping", script)
    assert stop_branch
    assert set(stop_branch.group(1).split("|")) == {
        "RUNNING",
        "STARTING",
        "INITIALIZING",
        "PENDING",
    }


def _run_gate(
    tmp_path: Path,
    *,
    author_association: str,
    labels: list[str],
    event_name: str = "pull_request_target",
    is_fork: bool = True,
) -> tuple[str, str]:
    """Run the gate step's shell with a stubbed ``gh`` and return (notice, skip)."""
    if shutil.which("bash") is None or shutil.which("jq") is None:
        pytest.skip("bash and jq are required")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(parents=True)
    meta = json.dumps(
        {
            "state": "OPEN",
            "isDraft": False,
            "labels": [{"name": name} for name in labels],
        }
    )
    gh = bin_dir / "gh"
    gh.write_text(f"#!/bin/sh\nprintf '%s' '{meta}'\n", encoding="utf-8")
    gh.chmod(0o755)
    output = tmp_path / "github_output"
    output.touch()
    env = {
        "PATH": f"{bin_dir}:{shutil.os.environ['PATH']}",
        "GITHUB_OUTPUT": str(output),
        "GH_TOKEN": "x",
        "GH_REPO": "preloop/preloop",
        "PR_NUMBER": "1116",
        "EVENT_NAME": event_name,
        "PROD_REVIEW": "enabled",
        "IS_FORK": "true" if is_fork else "false",
        "AUTHOR_ASSOCIATION": author_association,
    }
    out = subprocess.run(
        ["bash", "-c", _steps()["gate"]["run"]],
        env=env,
        check=True,
        capture_output=True,
        text=True,
    )
    notice = re.search(r"::notice title=Preloop review skipped::(.*)", out.stdout)
    skip = output.read_text(encoding="utf-8").strip()
    return (notice.group(1) if notice else "", skip)


def test_gate_skips_a_fork_pr_from_a_contributor_without_the_label(
    tmp_path: Path,
) -> None:
    # PR #1116 (2026-10-01): a CONTRIBUTOR fork PR never reached the reviewer.
    notice, skip = _run_gate(tmp_path, author_association="CONTRIBUTOR", labels=[])
    assert skip == "skip=true"
    assert "Fork PR #1116 from a CONTRIBUTOR author" in notice
    assert "preloop-review" in notice


def test_gate_reviews_a_fork_pr_a_maintainer_labelled(tmp_path: Path) -> None:
    notice, skip = _run_gate(
        tmp_path, author_association="CONTRIBUTOR", labels=["preloop-review"]
    )
    assert skip == "skip=false"
    assert notice == ""


def test_gate_skip_label_beats_the_opt_in_label(tmp_path: Path) -> None:
    notice, skip = _run_gate(
        tmp_path,
        author_association="MEMBER",
        labels=["preloop-review", "preloop-skip-review"],
    )
    assert skip == "skip=true"
    assert "preloop-skip-review" in notice


def test_gate_reviews_a_fork_pr_from_a_member_without_a_label(tmp_path: Path) -> None:
    for association in ("OWNER", "MEMBER", "COLLABORATOR"):
        _, skip = _run_gate(
            tmp_path / association, author_association=association, labels=[]
        )
        assert skip == "skip=false", association


def test_label_events_only_retrigger_for_the_two_owned_labels() -> None:
    doc = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    on = doc.get("on") or doc[True]
    assert "workflow_call" in on
    assert "pull_request" not in on
    for event in ("pull_request_target",):
        assert {"labeled", "unlabeled"} <= set(on[event]["types"]), event
    condition = doc["jobs"]["trigger"]["if"]
    assert (
        "github.event.action != 'labeled' || github.event.label.name == 'preloop-review'"
        in condition
    )
    assert (
        "github.event.action != 'unlabeled' || github.event.label.name == 'preloop-skip-review'"
        in condition
    )
    # Same-repo PRs: adding preloop-review or removing preloop-skip-review
    # starts a review (the clauses above already limit which labels).
    assert "github.event.action == 'labeled' ||" in condition
    assert "github.event.action == 'unlabeled'" in condition


EXEC_ID = "11111111-2222-4333-8444-555555555555"


def _run_trigger(
    tmp_path: Path, *, cli_exit: int, statuses: list[str], rerun: bool = False
) -> subprocess.CompletedProcess[str]:
    """Run the trigger step with stubbed ``gh``, ``preloop``, ``curl``, ``sleep``.

    The stub CLI prints the trigger line and exits ``cli_exit``. Each ``curl``
    read returns the next entry of ``statuses``; ``"ERR"`` is a failed read.
    """
    if shutil.which("bash") is None or shutil.which("jq") is None:
        pytest.skip("bash and jq are required")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(parents=True)
    (tmp_path / "forge-pr.json").write_text(json.dumps(GITHUB_PR), encoding="utf-8")
    (tmp_path / "statuses").write_text("\n".join(statuses) + "\n", encoding="utf-8")
    stubs = {
        "gh": f"#!/bin/sh\ncat '{tmp_path}/forge-pr.json'\n",
        "sleep": "#!/bin/sh\nexit 0\n",
        "curl": (
            "#!/bin/sh\n"
            f"f='{tmp_path}/statuses'\n"
            'next=$(head -n1 "$f"); tail -n +2 "$f" > "$f.n"; mv "$f.n" "$f"\n'
            '[ -n "$next" ] || exit 7\n'
            '[ "$next" = ERR ] && exit 92\n'
            'printf \'{"status":"%s"}\' "$next"\n'
        ),
    }
    for name, body in stubs.items():
        path = bin_dir / name
        path.write_text(body, encoding="utf-8")
        path.chmod(0o755)
    cli_dir = tmp_path / "preloop-bin"
    cli_dir.mkdir()
    cli = cli_dir / "preloop"
    cli.write_text(
        "#!/bin/sh\ncat > /dev/null\n"
        f"echo 'Triggered flow f (execution {EXEC_ID}, status PENDING)'\n"
        "echo 'Error: failed to read execution: failed to read response body: "
        "stream error: stream ID 41; INTERNAL_ERROR; received from peer' >&2\n"
        f"exit {cli_exit}\n",
        encoding="utf-8",
    )
    cli.chmod(0o755)
    env = {
        "PATH": f"{bin_dir}:{shutil.os.environ['PATH']}",
        "RUNNER_TEMP": str(tmp_path),
        "GH_TOKEN": "x",
        "GH_REPO": "preloop/preloop",
        "PRELOOP_TOKEN": "synthetic-token",
        "PRELOOP_URL": "https://preloop.example.com",
        "PRELOOP_FLOW": "Pull Request Reviewer",
        "PR_NUMBER": "1116",
        "EVENT_HEAD_SHA": "",
        "EVENT_ACTION": "synchronize",
        "REVIEW_RERUN": "true" if rerun else "",
        "RUN_URL": "https://github.com/preloop/preloop/actions/runs/1",
        "PRELOOP_DISABLE_TELEMETRY": "true",
    }
    return subprocess.run(
        ["bash", "-e", "-c", _steps()["trigger"]["run"]],
        env=env,
        capture_output=True,
        text=True,
    )


def test_stream_error_on_a_running_execution_waits_for_its_verdict(
    tmp_path: Path,
) -> None:
    # #1683: the CLI lost its poll to a reset stream while the review was
    # still running; the step must not fail (and so trigger a stop) for that.
    out = _run_trigger(
        tmp_path, cli_exit=1, statuses=["ERR", "RUNNING", "ERR", "SUCCEEDED"]
    )
    assert out.returncode == 0, out.stdout + out.stderr
    assert f"Execution {EXEC_ID} SUCCEEDED" in out.stdout


def test_stream_error_after_completion_reports_the_success(tmp_path: Path) -> None:
    out = _run_trigger(tmp_path, cli_exit=1, statuses=["SUCCEEDED"])
    assert out.returncode == 0, out.stdout + out.stderr


@pytest.mark.parametrize("status", ["FAILED", "STOPPED", "TIMEOUT"])
def test_a_genuinely_failed_execution_still_fails(tmp_path: Path, status: str) -> None:
    out = _run_trigger(tmp_path, cli_exit=1, statuses=["RUNNING", status])
    assert out.returncode == 1
    assert f"ended {status}" in out.stderr


def test_unreadable_execution_fails_after_bounded_retries(tmp_path: Path) -> None:
    out = _run_trigger(tmp_path, cli_exit=1, statuses=["ERR"] * 11)
    assert out.returncode == 1
    assert "11 times in a row" in out.stderr


def test_cli_success_needs_no_extra_read(tmp_path: Path) -> None:
    out = _run_trigger(tmp_path, cli_exit=0, statuses=[])
    assert out.returncode == 0, out.stdout + out.stderr


def test_explicit_rerun_requests_a_full_review(tmp_path: Path) -> None:
    out = _run_trigger(tmp_path, cli_exit=0, statuses=[], rerun=True)
    assert out.returncode == 0, out.stdout + out.stderr
    payload = json.loads((tmp_path / "preloop-payload.json").read_text())
    assert payload["type"] == "pull_request_review_requested"


FAKE_GH = """#!/usr/bin/env python3
import json, os, subprocess, sys
args = sys.argv[1:]
path = next(a for a in args if a.startswith("repos/"))
routes = json.load(open(os.environ["FAKE_ROUTES"]))
body = next(v for k, v in routes.items() if path.split("?")[0].endswith(k))
data = json.dumps(body)
if "--jq" in args:
    expr = args[args.index("--jq") + 1]
    data = subprocess.run(["jq", "-r", expr], input=data, text=True,
                          capture_output=True, check=True).stdout
sys.stdout.write(data)
"""


def _run_fast_admission(
    tmp_path: Path,
    *,
    fast: str,
    reviews: list[dict[str, Any]],
    event_name: str = "pull_request_target",
    action: str = "synchronize",
    label: str = "",
    is_fork: bool = False,
    run_head: str = HEAD_SHA,
) -> tuple[int, str]:
    """Run the fast-admission step against stubbed API routes."""
    if shutil.which("bash") is None or shutil.which("jq") is None:
        pytest.skip("bash and jq are required")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(parents=True)
    gh = bin_dir / "gh"
    gh.write_text(FAKE_GH, encoding="utf-8")
    gh.chmod(0o755)
    routes = {
        "/pulls/7/reviews": reviews,
        "/pulls/7": {"state": "open", "head": {"sha": HEAD_SHA}},
        "/runs/99/jobs": {"jobs": [{"name": "CI Fast", "conclusion": fast}]},
        "/runs/99": {"head_sha": run_head, "event": "pull_request"},
    }
    (tmp_path / "routes.json").write_text(json.dumps(routes), encoding="utf-8")
    output = tmp_path / "github_output"
    output.touch()
    env = {
        "PATH": f"{bin_dir}:{shutil.os.environ['PATH']}",
        "GITHUB_OUTPUT": str(output),
        "GITHUB_EVENT_NAME": event_name,
        "EVENT_ACTION": action,
        "EVENT_LABEL": label,
        "IS_FORK": "true" if is_fork else "false",
        "PRELOOP_DISABLE_TELEMETRY": "true",
        "FAKE_ROUTES": str(tmp_path / "routes.json"),
        "GH_REPO": "preloop/preloop",
        "PR_NUMBER": "7",
        "EXPECTED_HEAD": HEAD_SHA,
        "CI_RUN_ID": "99",
    }
    out = subprocess.run(
        ["bash", "-c", _steps()["fast-admission"]["run"]],
        env=env,
        capture_output=True,
        text=True,
    )
    return out.returncode, output.read_text(encoding="utf-8")


def _review(
    user_type: str,
    state: str = "APPROVED",
    login: str = "preloop[bot]",
    body: str | None = "Preloop has reviewed this PR.",
) -> dict[str, Any]:
    return {
        "id": 1,
        "commit_id": HEAD_SHA,
        "state": state,
        "body": body,
        "user": {"type": user_type, "login": login},
    }


def test_fast_admission_admits_green_current_head(tmp_path: Path) -> None:
    """A green CI Fast on the current head admits an unreviewed head."""
    code, output = _run_fast_admission(tmp_path, fast="success", reviews=[])
    assert code == 0
    assert f"head={HEAD_SHA}" in output
    assert "reviewed=true" not in output


@pytest.mark.parametrize("fast", ["failure", "cancelled", "skipped"])
def test_fast_admission_rejects_a_red_fast_tier(tmp_path: Path, fast: str) -> None:
    """A failed fast gate never starts a review."""
    code, _ = _run_fast_admission(tmp_path, fast=fast, reviews=[])
    assert code != 0


def test_fast_admission_rejects_a_run_for_another_head(tmp_path: Path) -> None:
    """A green run for a stale head does not admit the current one."""
    code, _ = _run_fast_admission(
        tmp_path, fast="success", reviews=[], run_head="d" * 40
    )
    assert code != 0


def test_fast_admission_dedups_only_on_bot_reviews(tmp_path: Path) -> None:
    """A human review is not a Preloop review; a bot review of the head is."""
    _, human = _run_fast_admission(
        tmp_path / "h", fast="success", reviews=[_review("User", login="octocat")]
    )
    assert "reviewed=true" not in human
    # CodeQL posts a COMMENTED review on the head; it is not a Preloop review.
    _, codeql = _run_fast_admission(
        tmp_path / "c",
        fast="success",
        reviews=[_review("Bot", "COMMENTED", login="github-advanced-security[bot]")],
    )
    assert "reviewed=true" not in codeql
    _, bot = _run_fast_admission(
        tmp_path / "b", fast="success", reviews=[_review("Bot", "COMMENTED")]
    )
    assert "reviewed=true" in bot
    _, dispatched = _run_fast_admission(
        tmp_path / "d",
        fast="success",
        reviews=[_review("Bot")],
        event_name="workflow_dispatch",
    )
    assert "reviewed=true" not in dispatched
    assert "rerun=true" in dispatched


@pytest.mark.parametrize(
    ("action", "label", "is_fork", "skip"),
    [
        ("labeled", "preloop-review", False, False),
        ("labeled", "preloop-review", True, True),
        ("unlabeled", "preloop-skip-review", False, True),
        ("synchronize", "", False, True),
    ],
)
def test_only_same_repo_review_label_repeats_a_completed_head(
    tmp_path: Path, action: str, label: str, is_fork: bool, skip: bool
) -> None:
    """An explicit same-repository opt-in can repeat a review on the same SHA."""
    code, output = _run_fast_admission(
        tmp_path,
        fast="success",
        reviews=[_review("Bot")],
        action=action,
        label=label,
        is_fork=is_fork,
    )
    assert code == 0
    assert ("reviewed=true" in output) is skip
    assert ("rerun=true" in output) is not skip


@pytest.mark.parametrize("body", [None, "", " \n\t"])
def test_fast_admission_ignores_bot_inline_reply_reviews(
    tmp_path: Path, body: str | None
) -> None:
    """An inline thread reply creates an empty COMMENTED review, not a verdict."""
    code, output = _run_fast_admission(
        tmp_path,
        fast="success",
        reviews=[_review("Bot", "COMMENTED", body=body)],
    )
    assert code == 0
    assert "reviewed=true" not in output


@pytest.mark.parametrize("state", ["APPROVED", "CHANGES_REQUESTED"])
def test_fast_admission_keeps_explicit_bot_verdicts(tmp_path: Path, state: str) -> None:
    """An explicit verdict remains a receipt even when its body is empty."""
    code, output = _run_fast_admission(
        tmp_path, fast="success", reviews=[_review("Bot", state, body="")]
    )
    assert code == 0
    assert "reviewed=true" in output


def _concurrency_lane(event: str, action: str, label: str, fork: bool) -> str:
    """Evaluate the concurrency-group lane expression for one event.

    The expression only uses ``==``, ``!=``, ``&&``, ``||``, parentheses,
    string literals and ``github.*`` lookups, so a token rewrite into Python
    evaluates it faithfully (``a && b || c`` keeps Actions' value semantics).
    """
    doc = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    group = doc["concurrency"]["group"]
    expression = group.rsplit("${{", 1)[1].rsplit("}}", 1)[0]
    values = {
        "github.event_name": event,
        "github.event.action": action,
        "github.event.label.name": label,
        "github.event.pull_request.head.repo.full_name": (
            "someone/preloop" if fork else "preloop/preloop"
        ),
        "github.repository": "preloop/preloop",
    }
    python = expression.replace("&&", " and ").replace("||", " or ")
    for name in sorted(values, key=len, reverse=True):
        python = python.replace(name, repr(values[name]))
    assert "github." not in python, python
    return eval(python)  # noqa: S307 - expression read from our own workflow


@pytest.mark.parametrize("fork", [False, True])
@pytest.mark.parametrize(
    ("action", "label", "lane"),
    [
        ("labeled", "preloop-review", "review"),
        ("unlabeled", "preloop-skip-review", "review"),
        ("labeled", "needs-triage", "noop"),
        ("unlabeled", "needs-triage", "noop"),
        ("labeled", "preloop-skip-review", "noop"),
    ],
)
def test_only_owned_label_changes_join_the_review_lane(
    fork: bool, action: str, label: str, lane: str
) -> None:
    """Any other label change must not cancel a running review, fork or not."""
    assert _concurrency_lane("pull_request_target", action, label, fork) == lane


@pytest.mark.parametrize(
    ("event", "fork", "lane"),
    [
        ("pull_request", False, "review"),
        ("pull_request_target", True, "review"),
        ("pull_request_target", False, "noop"),
        ("pull_request", True, "noop"),
    ],
)
def test_push_events_keep_one_review_lane_per_pr(
    event: str, fork: bool, lane: str
) -> None:
    """Same-repo pushes review via CI, fork pushes via pull_request_target."""
    assert _concurrency_lane(event, "synchronize", "", fork) == lane

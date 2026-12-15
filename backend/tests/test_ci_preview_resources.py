"""Preview sizing is explicit; ordinary chart consumers keep their defaults."""

from pathlib import Path
import subprocess

import yaml

ROOT = Path(__file__).resolve().parents[2]


def test_only_preview_deployments_use_the_small_profile() -> None:
    ci = yaml.safe_load((ROOT / ".gitlab-ci.yml").read_text())
    users = {
        name
        for name, job in ci.items()
        if isinstance(job, dict) and job.get("extends") == ".deploy:template"
    }
    assert users == {"deploy:test", "deploy:review"}
    command = next(
        step
        for step in ci[".deploy:template"]["script"]
        if step.startswith("helm upgrade")
    )
    assert "--values ./helm/preloop/values-ci.yaml" in command
    assert "--post-renderer ./helm/preloop/ci-post-renderer.py" in command


def test_review_pipeline_only_builds_deploys_and_cleans_up() -> None:
    """Preview selection must not start the full suite or publish latest."""
    ci = yaml.safe_load((ROOT / ".gitlab-ci.yml").read_text())
    workflow = str(ci["workflow"]["rules"])
    assert '"web"' in workflow and '"api"' in workflow
    assert '"push"' not in workflow and '"merge_request_event"' not in workflow
    assert ci["variables"]["OSS_MODE"]["options"] == ["full", "review"]
    for name in ("build:backend", "build:frontend"):
        script = "\n".join(ci[name]["script"])
        assert 'if [ "$CI_COMMIT_BRANCH" = "$CI_DEFAULT_BRANCH" ]' in script
        assert '[ "$OSS_MODE" = full ]' in script
        assert "--no-push-cache" in script
    for name in (".deploy:template", ".stop-env:template"):
        assert ci[name]["tags"] == ["k8s"]
    deploy = "\n".join(ci[".deploy:template"]["script"])
    assert "database.cnpg.lifecycle.terminationGracePeriodSeconds=0" in deploy
    assert 'database.cnpg.auth.password="${PREVIEW_DB_PASSWORD}"' in deploy
    assert 'environment.jwtSecret="${PREVIEW_JWT}"' in deploy
    review = ci["deploy:review"]
    assert review["rules"][0] == {"if": '$OSS_MODE == "review"', "when": "on_success"}
    assert review["rules"][1]["when"] == "manual"
    assert review["environment"]["auto_stop_in"] == "1 day"
    stop = ci[review["environment"]["on_stop"]]
    assert stop["needs"] == ["deploy:review"]
    assert stop["variables"]["ENV_NAME"] == review["variables"]["ENV_NAME"]
    for name, job in ci.items():
        if not isinstance(job, dict) or "stage" not in job or name.startswith("."):
            continue
        if name in {"build:backend", "build:frontend", "deploy:review", "smoke"}:
            continue
        assert job["rules"] == [{"if": '$OSS_MODE == "full"'}], name
    for name in (".test:unit:template", ".test:integration:template"):
        assert ci[name]["rules"] == ci[".full-suite"]["rules"]


def test_preview_credentials_are_removed_by_default() -> None:
    """A new preview job must not inherit integration credentials."""
    ci = yaml.safe_load((ROOT / ".gitlab-ci.yml").read_text())
    guard = next(
        step
        for step in ci[".deploy:template"]["script"]
        if "unset OPENAI_API_KEY" in step
    )
    credentials = {
        key: "dummy"
        for key in (
            "OPENAI_API_KEY",
            "ANTHROPIC_API_KEY",
            "SMTP_USERNAME",
            "SMTP_PASSWORD",
            "APNS_AUTH_KEY",
            "FCM_CREDENTIALS_JSON",
        )
    }
    for namespace in (ci["deploy:review"]["variables"]["NAMESPACE"], "another", ""):
        env = subprocess.check_output(
            ["/bin/sh", "-ec", guard + "\n/usr/bin/env"],
            env={
                **credentials,
                "NAMESPACE": namespace,
                "APNS_ENABLED": "true",
                "FCM_ENABLED": "true",
            },
            text=True,
        ).splitlines()
        assert not credentials.keys() & {line.split("=")[0] for line in env}
        assert {"APNS_ENABLED=false", "FCM_ENABLED=false"} <= set(env)

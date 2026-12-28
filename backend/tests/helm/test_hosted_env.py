"""The hosted switch reaches every workload that runs the backend.

``PRELOOP_HOSTED`` is what makes a process the hosted service: plans, limits
and the metering of built-in models all ask for it. The chart used to set it
on the API alone, so the gateway, which is where model calls are made, and the
workers behaved as a self-hosted install and metered nothing.

A workload is in scope when it runs the backend image. One that is added
without the helper fails here, whether or not the default values render it.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from typing import Dict, Iterator, List

import pytest
import yaml

from tests.helm.chart_helpers import (
    CHART_DIR,
    TEST_JWT_SECRET,
    helm_template_all,
    load_values,
    offline_chart,
)

HELPER = 'include "preloop.hostedEnv"'
BACKEND_IMAGE = re.compile(r"\.Values\.image\.repository")
WORKLOAD_KINDS = {"Deployment", "StatefulSet", "Job", "CronJob", "DaemonSet"}
# Every optional workload, so that none is skipped for being off by default.
EVERY_WORKLOAD = [
    "chatWorker.enabled=true",
    "healthMonitor.enabled=true",
    "seed.enabled=true",
    "cleanup.enabled=true",
]
HOSTED = "PRELOOP_HOSTED"
SETTINGS = {
    "environment.hosted=true": (HOSTED, "1"),
    "environment.hostedMeterObserveOnly=true": (
        "PRELOOP_HOSTED_METER_OBSERVE_ONLY",
        "1",
    ),
    "environment.hostedMeterRefusalsStart=2027-01-15": (
        "PRELOOP_HOSTED_METER_REFUSALS_START",
        "2027-01-15",
    ),
    "environment.prepaidCreditsEnabled=true": (
        "BILLING_PREPAID_CREDITS_ENABLED",
        "true",
    ),
}


def _containers(doc: Dict) -> List[Dict]:
    spec = doc["spec"]
    if doc["kind"] == "CronJob":
        spec = spec["jobTemplate"]["spec"]
    pod = spec["template"]["spec"]
    return list(pod.get("initContainers") or []) + list(pod.get("containers") or [])


def _backend_envs(rendered: str) -> Iterator[tuple[str, Dict[str, str]]]:
    """Yield the env of every container that runs the backend image."""
    image = load_values()["image"]["repository"]
    for doc in yaml.safe_load_all(rendered):
        if not doc or doc.get("kind") not in WORKLOAD_KINDS:
            continue
        for container in _containers(doc):
            if not str(container.get("image", "")).startswith(f"{image}:"):
                continue
            name = f"{doc['kind']}/{doc['metadata']['name']}/{container['name']}"
            yield (
                name,
                {
                    entry["name"]: entry.get("value")
                    for entry in container.get("env") or []
                },
            )


def test_the_switch_reaches_every_backend_workload() -> None:
    rendered = helm_template_all([*EVERY_WORKLOAD, "environment.hosted=true"])
    envs = dict(_backend_envs(rendered))
    missing = [name for name, env in envs.items() if env.get(HOSTED) != "1"]
    assert not missing, missing
    # The roles that make or meter model calls, by name, so that a change to
    # the image rule above cannot empty this test.
    for role in (
        "preloop-api",
        "preloop-gateway",
        "preloop-chat-worker",
        "preloop-preloop-sync-worker-default",
        "preloop-preloop-sync-worker-flow-execution",
        "preloop-preloop-sync-scheduler",
        "preloop-preloop-sync-monitor",
    ):
        assert any(name.split("/")[1] == role for name in envs), role


def test_every_template_that_runs_the_backend_includes_the_helper() -> None:
    """A workload the default values leave off is held to the same rule."""
    missing = []
    for template in sorted((CHART_DIR / "templates").glob("*.yaml")):
        text = template.read_text()
        images = len(BACKEND_IMAGE.findall(text))
        if images and text.count(HELPER) < images:
            missing.append(template.name)
    assert not missing, (
        "these templates run the backend image without "
        f'{{{{ include "preloop.hostedEnv" }}}}: {missing}'
    )


def test_the_switch_is_rendered_from_one_place() -> None:
    names = [name for name, _ in SETTINGS.values()]
    inline = [
        f"{template.name}: {name}"
        for template in sorted((CHART_DIR / "templates").glob("*.yaml"))
        for name in names
        if name in template.read_text()
    ]
    assert not inline, inline


def test_nothing_is_rendered_while_unset() -> None:
    rendered = helm_template_all(EVERY_WORKLOAD)
    names = {name for name, _ in SETTINGS.values()}
    envs = list(_backend_envs(rendered))
    assert envs
    for workload, env in envs:
        assert not names & set(env), workload


def test_metering_settings_reach_the_same_workloads() -> None:
    """The API and the gateway must not disagree about how calls are metered."""
    rendered = helm_template_all([*EVERY_WORKLOAD, *SETTINGS])
    envs = list(_backend_envs(rendered))
    assert envs
    for workload, env in envs:
        for name, value in SETTINGS.values():
            assert env.get(name) == value, (workload, name)


def test_each_setting_renders_only_its_own_variable() -> None:
    names = {name for name, _ in SETTINGS.values()}
    for override, (name, _) in SETTINGS.items():
        rendered = helm_template_all([override])
        for workload, env in _backend_envs(rendered):
            assert names & set(env) == {name}, (workload, override)


def test_refusal_start_takes_a_leap_day() -> None:
    rendered = helm_template_all(["environment.hostedMeterRefusalsStart=2028-02-29"])
    for _, env in _backend_envs(rendered):
        assert env["PRELOOP_HOSTED_METER_REFUSALS_START"] == "2028-02-29"


@pytest.mark.parametrize(
    "value",
    ["tomorrow", "15-01-2027", "2027-1-5", "2027-02-30", "2027-13-01", "2027-02-29"],
)
def test_refusal_start_must_be_a_date(value: str) -> None:
    """A mistyped date fails the render instead of silently never starting.

    That includes a day the calendar does not have: the process would read
    it as no day at all and go on observing.
    """
    helm = shutil.which("helm")
    if helm is None:  # pragma: no cover - depends on the local toolchain
        pytest.skip("helm binary not available")
    with offline_chart() as chart_dir:
        result = subprocess.run(
            [
                helm,
                "template",
                "preloop",
                str(chart_dir),
                "--set",
                f"environment.jwtSecret={TEST_JWT_SECRET}",
                "--set-string",
                f"environment.hostedMeterRefusalsStart={value}",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
    assert result.returncode != 0
    assert "hostedMeterRefusalsStart must be a UTC date" in result.stderr

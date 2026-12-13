"""Deployment overlap and crash recovery budgets for flow workers."""

import pytest
import yaml

from tests.helm.chart_helpers import helm_template


@pytest.mark.parametrize("wait", [3600, 7200])
def test_flow_rollout_window(wait: int) -> None:
    manifests = helm_template(
        "templates/spacesync-worker-deployment.yaml",
        [
            f"flowExecution.maxWaitSeconds={wait}",
            "flowExecution.terminationGracePeriodSeconds=90",
        ],
    )
    pools = {
        m["metadata"]["labels"]["app"]: m["spec"]
        for m in yaml.safe_load_all(manifests)
        if m
    }
    spec = pools["preloop-sync-worker-flow-execution"]
    assert spec["strategy"]["rollingUpdate"] == {"maxSurge": 1, "maxUnavailable": 0}
    pod = spec["template"]["spec"]
    container = pod["containers"][0]
    env = {v["name"]: v.get("value") for v in container["env"]}
    assert (
        env["FLOW_WORKER_READY_FILE"]
        in container["readinessProbe"]["exec"]["command"][-1]
    )
    drain = int(env["FLOW_EXECUTION_DRAIN_SECONDS"])
    assert drain >= max(86400 + 300, wait + 60)
    assert pod["terminationGracePeriodSeconds"] >= drain + 90
    assert (
        int(env["FLOW_EXECUTION_CLAIM_STALE_SECONDS"])
        + int(env["FLOW_EXECUTION_RECLAIM_INTERVAL_SECONDS"])
        < 30
    )
    assert (
        "readinessProbe"
        not in pools["preloop-sync-worker-default"]["template"]["spec"]["containers"][0]
    )

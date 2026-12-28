"""Execution configuration reaches each lifecycle consumer with read-only keys."""

import pytest
import yaml

from .chart_helpers import helm_template_all


def test_remote_execution_secret_and_settings():
    rendered = helm_template_all(
        [
            "agentExecution.kubeconfigSecret=example-execution",
            "agentExecution.namespace.create=false",
            "agentExecution.namespace.name=example-remote-agents",
            "agentExecution.priorityClassName=example-flow-prod",
            "agentExecution.apiUrl=https://example.com",
            "agentExecution.gatewayUrl=https://example.com/openai/v1",
        ]
    )
    count = 0
    for resource in yaml.safe_load_all(rendered):
        if not resource or resource.get("kind") != "Deployment":
            continue
        for container in resource["spec"]["template"]["spec"]["containers"]:
            env = {
                entry["name"]: entry.get("value") for entry in container.get("env", [])
            }
            if "PRELOOP_EXECUTION_KUBECONFIG" not in env:
                continue
            count += 1
            assert env["AGENT_EXECUTION_NAMESPACE"] == "example-remote-agents"
            assert (
                env["PRELOOP_EXECUTION_KUBECONFIG"]
                == "/var/run/preloop/execution/kubeconfig"
            )
            assert env["PRELOOP_EXECUTION_PRIORITY_CLASS"] == "example-flow-prod"
            mount = next(
                item
                for item in container["volumeMounts"]
                if item["name"] == "execution-kubeconfig"
            )
            assert mount["readOnly"] is True
            volumes = resource["spec"]["template"]["spec"]["volumes"]
            volume = next(
                item for item in volumes if item["name"] == "execution-kubeconfig"
            )
            assert volume["secret"]["secretName"] == "example-execution"
    assert count >= 3


def test_remote_execution_does_not_provision_local_agent_resources():
    rendered = helm_template_all(
        [
            "agentExecution.kubeconfigSecret=example-execution",
            "agentExecution.namespace.create=true",
            "agentExecution.namespace.name=example-remote-agents",
            "agentExecution.rbac.create=true",
            "agentExecution.networkPolicy.enabled=true",
            "agentExecution.networkPolicy.cilium.enabled=true",
        ]
    )
    for resource in yaml.safe_load_all(rendered):
        if not resource:
            continue
        assert resource.get("kind") not in {"Namespace", "ResourceQuota", "LimitRange"}
        labels = resource.get("metadata", {}).get("labels", {})
        assert labels.get("app.kubernetes.io/component") != "agent-execution"


def _execution_containers(overrides: list[str]) -> dict[str, tuple[dict, dict]]:
    """Return env and volume mounts of every container with execution access."""
    found = {}
    for resource in yaml.safe_load_all(helm_template_all(overrides)):
        if not resource or resource.get("kind") != "Deployment":
            continue
        for container in resource["spec"]["template"]["spec"]["containers"]:
            env = {item["name"]: item.get("value") for item in container.get("env", [])}
            mounts = {
                item["name"]: item for item in container.get("volumeMounts") or []
            }
            if "PRELOOP_EXECUTION_KUBECONFIG" in env:
                name = f"{resource['metadata']['name']}/{container['name']}"
                found[name] = (env, mounts)
    return found


REMOTE = [
    "agentExecution.kubeconfigSecret=example-execution",
    "chatWorker.enabled=true",
]


def test_next_cluster_reaches_every_process_with_the_execution_mount():
    containers = _execution_containers(
        [*REMOTE, "agentExecution.next.kubeconfigKey=next-kubeconfig"]
    )
    assert containers.keys() == _execution_containers(REMOTE).keys()
    assert len(containers) >= 4
    for env, mounts in containers.values():
        root = "/var/run/preloop/execution"
        assert env["PRELOOP_EXECUTION_NEXT_KUBECONFIG"] == f"{root}/next-kubeconfig"
        assert env["PRELOOP_EXECUTION_NEXT_ACCOUNTS_FILE"] == f"{root}/next-accounts"
        # A subPath mount would never see the updated list or rotated tokens.
        assert mounts["execution-kubeconfig"]["mountPath"] == root
        assert "subPath" not in mounts["execution-kubeconfig"]


def test_next_cluster_is_off_by_default():
    for env, _ in _execution_containers(REMOTE).values():
        assert not [name for name in env if name.startswith("PRELOOP_EXECUTION_NEXT")]


def test_next_cluster_requires_the_execution_secret():
    with pytest.raises(AssertionError, match="agentExecution.kubeconfigSecret"):
        helm_template_all(["agentExecution.next.kubeconfigKey=next-kubeconfig"])

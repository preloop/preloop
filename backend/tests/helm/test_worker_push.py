"""Flow execution workers can deliver push through the API's push providers."""

import pytest
import yaml

from tests.helm.chart_helpers import helm_template


@pytest.mark.parametrize(
    "apns_enabled,fcm_enabled", [(True, False), (False, True), (False, False)]
)
def test_flow_worker_inherits_push_settings(
    apns_enabled: bool, fcm_enabled: bool
) -> None:
    overrides = [
        "worker.pools[0].name=flow-execution",
        "worker.pools[0].replicaCount=1",
        "worker.pools[0].tasks[0]=execute_flow",
        "flowExecution.workerEnabled=true",
        "existingSecret=shared-credentials",
        f"apns.enabled={str(apns_enabled).lower()}",
        "apns.teamId=example-team",
        "apns.keyId=example-key",
        "apns.bundleId=com.example.app",
        "apns.useSandbox=true",
        f"fcm.enabled={str(fcm_enabled).lower()}",
    ]

    def push_env(template: str) -> dict[str, dict]:
        deployment = yaml.safe_load(
            helm_template(f"templates/{template}-deployment.yaml", overrides=overrides)
        )
        env = deployment["spec"]["template"]["spec"]["containers"][0]["env"]
        return {
            entry["name"]: entry
            for entry in env
            if entry["name"].startswith(("APNS_", "FCM_"))
        }

    api = push_env("api")
    assert ("APNS_AUTH_KEY" in api) is apns_enabled
    assert ("FCM_CREDENTIALS_JSON" in api) is fcm_enabled
    assert push_env("spacesync-worker") == api

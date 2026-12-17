"""Only the API can receive the optional correlation key."""

import yaml

from tests.helm.chart_helpers import helm_template


def test_browser_secret_is_explicit_and_api_only() -> None:
    name = "PRELOOP_BROWSER_CORRELATION_SECRET"
    settings = ["browserCorrelation.existingSecret=browser-security"]
    template = "templates/api-deployment.yaml"
    assert name not in helm_template(template)
    api = yaml.safe_load(helm_template(template, settings))
    env = api["spec"]["template"]["spec"]["containers"][0]["env"]
    assert [entry for entry in env if entry["name"] == name] == [
        {
            "name": name,
            "valueFrom": {"secretKeyRef": {"name": "browser-security", "key": name}},
        }
    ]
    for other in ("gateway-deployment", "spacesync-worker-deployment", "secret"):
        assert name not in helm_template(f"templates/{other}.yaml", settings)

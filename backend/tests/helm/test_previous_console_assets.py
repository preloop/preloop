"""A tab opened before an upgrade can still fetch the replaced build's files."""

import yaml

from tests.helm.chart_helpers import helm_template
from tests.test_nginx_route_parity import _parse_locations

IMAGE = "registry.example.com/console:1.2.3"


def _console(args: list[str] | None = None) -> tuple[dict, str]:
    deployment = yaml.safe_load(
        helm_template("templates/frontend-deployment.yaml", args)
    )
    config = yaml.safe_load(helm_template("templates/configmap-nginx.yaml", args))
    return deployment["spec"]["template"]["spec"], config["data"][
        "default.conf.template"
    ]


def test_previous_assets_are_off_by_default() -> None:
    """The default chart starts from one image and one set of files."""
    pod, config = _console()
    assert "initContainers" not in pod
    assert [volume["name"] for volume in pod["volumes"]] == ["nginx-config"]
    assert "previous" not in config


def test_previous_assets_are_read_after_the_current_ones() -> None:
    """The named image fills a volume that nginx tries second, then 404s."""
    pod, config = _console([f"console.previousImage={IMAGE}"])
    (copy,) = pod["initContainers"]
    assert copy["image"] == IMAGE
    (target,) = copy["volumeMounts"]
    mounts = {m["name"]: m for m in pod["containers"][0]["volumeMounts"]}
    assert mounts[target["name"]]["readOnly"] is True
    assert {"name": target["name"], "emptyDir": {}} in pod["volumes"]

    bodies = {path: body for _, path, body in _parse_locations(config)}
    static = next(body for path, body in bodies.items() if "js|css" in path)
    assert "try_files $uri @previous_assets;" in static
    previous = bodies["@previous_assets"]
    assert f"root {mounts[target['name']]['mountPath']};" in previous
    assert "try_files $uri =404;" in previous
    assert "X-Content-Type-Options" in previous

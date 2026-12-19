"""Check the response header budget at every proxy in front of the API."""

from string import Template

import pytest
import yaml

from tests.helm.chart_helpers import helm_template
from tests.test_nginx_csp import run_envsh
from tests.test_nginx_route_parity import DOCKER_TEMPLATE, _parse_locations


def test_console_excludes_provider_queries_from_access_log() -> None:
    """Both console templates run under the same query-sensitive log guard."""
    config = DOCKER_TEMPLATE.with_name("nginx.conf").read_text()
    assert "map $uri $log_console_request" in config
    assert "oauth/authorize|oauth/callback)/?$ 0;" in config
    assert "main if=$log_console_request;" in config


def _render_docker() -> str:
    """Expand entrypoint variables while leaving nginx variables intact."""
    result = run_envsh({})
    assert result.returncode == 0, result.stderr
    mode, scripts, connections = result.stdout.splitlines()
    return Template(DOCKER_TEMPLATE.read_text()).safe_substitute(
        API_URL="http://api:8000",
        GATEWAY_URL="http://gateway:8000",
        NGINX_RESOLVER="127.0.0.11",
        HSTS_ENABLED="true",
        HSTS_MAX_AGE="31536000",
        HSTS_INCLUDE_SUBDOMAINS="false",
        HSTS_PRELOAD="false",
        CSP_MODE=mode,
        PRELOOP_CSP_SCRIPT_SRC=scripts,
        PRELOOP_CSP_CONNECT_SRC=connections,
    )


@pytest.mark.parametrize("source", ["docker", "helm"])
def test_api_response_buffers(source: str) -> None:
    """Cover both exact API routes and the prefix handling OAuth redirects."""
    if source == "helm":
        rendered = helm_template("templates/configmap-nginx.yaml")
        config = yaml.safe_load(rendered)["data"]["default.conf.template"]
    else:
        config = _render_docker()

    routes = set()
    for _, path, body in _parse_locations(config):
        if "/api/" not in path:
            continue
        routes.add(path)
        directives = {line.strip() for line in body.splitlines()}
        assert "proxy_buffer_size 32k;" in directives, path
        assert "proxy_buffers 4 32k;" in directives, path
        assert "proxy_busy_buffers_size 64k;" in directives, path
    assert {
        "/api/",
        "/api/v1/agents/permission-check",
        "/api/v1/agent-deployments",
    } <= routes

"""Static checks for the web image's default access log."""

import re
import shlex
from pathlib import Path

DOCKER = Path(__file__).resolve().parents[2] / "frontend" / "docker"


def _main_format() -> str:
    """Join the quoted fragments of the active main format."""
    config = (DOCKER / "nginx.conf").read_text()
    (body,) = re.findall(r"(?m)^\s*log_format\s+main\s+([^;]+);", config)
    return "".join(shlex.split(body))


def test_access_log_uses_only_query_free_request_fields() -> None:
    """Keep useful diagnostics even when an internal redirect changes the URI."""
    fmt = _main_format()
    assert fmt.startswith(
        "$remote_addr - $remote_user [$time_local] "
        '"$request_method $uri $server_protocol" $status $body_bytes_sent '
    )
    assert set(re.findall(r"\$\{?(\w+)", fmt)) <= {
        "remote_addr",
        "remote_user",
        "time_local",
        "request_method",
        "uri",
        "server_protocol",
        "status",
        "body_bytes_sent",
        "http_user_agent",
        "http_x_forwarded_for",
    }


def test_access_log_omits_referrers_on_follow_up_requests() -> None:
    """A later asset request can carry an OAuth return URL as its referrer."""
    assert _main_format().endswith(
        '$body_bytes_sent "-" "$http_user_agent" "$http_x_forwarded_for"'
    )


def test_server_inherits_main_logging_except_for_health() -> None:
    """Check the active destinations and inheritance through SPA fallbacks."""
    config = (DOCKER / "nginx.conf").read_text()
    template = (DOCKER / "nginx.conf.template").read_text()
    directives = re.sub(r"(?m)^\s*#.*$", "", config + "\n" + template)
    access_logs = re.findall(r"\baccess_log\s+([^;]+);", directives)
    assert [line.split() for line in access_logs] == [
        ["/var/log/nginx/access.log", "main", "if=$log_console_request"],
        ["off"],
    ]
    assert re.search(r"location\s+=\s+/health\s*\{\s*access_log\s+off;", template)
    assert re.findall(r"\berror_log\s+([^;]+);", directives) == [
        "/var/log/nginx/error.log"
    ]

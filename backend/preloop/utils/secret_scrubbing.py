"""Redaction of secrets from agent output before it is persisted or displayed.

This is the defense-in-depth half of the fix for the credential leak in issue
#173. The primary fix stops Preloop from putting tokens in git remote URLs at
all, but agent output is arbitrary: an agent can echo an environment variable,
paste a curl command, or print a URL it constructed itself. Anything that
reaches flow execution logs is visible in the console and over the API, so it
is scrubbed on the way in.

Applied to every agent log line, so patterns must be anchored and cheap.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Match, Optional, Pattern, Tuple

REDACTED = "[REDACTED]"

# Known token formats, most specific first. Each pattern keeps its
# human-recognizable prefix so a redacted log still says which kind of
# credential leaked, which is what an operator needs in order to rotate it.
_TOKEN_PATTERNS: List[Tuple[str, Pattern[str], str]] = [
    # GitHub fine-grained PAT, and the classic ghp_/gho_/ghu_/ghs_/ghr_ family.
    (
        "github_fine_grained_pat",
        re.compile(r"github_pat_[A-Za-z0-9_]{20,}"),
        f"github_pat_{REDACTED}",
    ),
    ("github_token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}"), f"ghp_{REDACTED}"),
    # GitLab personal/project/deploy tokens and CI job tokens.
    ("gitlab_pat", re.compile(r"\bglpat-[A-Za-z0-9_\-]{16,}"), f"glpat-{REDACTED}"),
    (
        "gitlab_token",
        re.compile(r"\bgl(?:ptt|rt|soat|ft|imt|agent)-[A-Za-z0-9_\-]{16,}"),
        f"gl-token-{REDACTED}",
    ),
    # Google API keys ("AIza" + 35 chars), used by Gemini/GCP and frequently
    # echoed inside error text and URLs (issue #184).
    ("google_api_key", re.compile(r"\bAIza[0-9A-Za-z_\-]{35}\b"), f"AIza{REDACTED}"),
    # OpenAI and Anthropic keys, which flow through the same containers.
    ("sk_key", re.compile(r"\bsk-ant-[A-Za-z0-9_\-]{16,}"), f"sk-ant-{REDACTED}"),
    ("sk_key", re.compile(r"\bsk-[A-Za-z0-9_\-]{20,}"), f"sk-{REDACTED}"),
    # Preloop's own API tokens.
    (
        "preloop_key",
        re.compile(r"\bpreloop_[A-Za-z0-9_\-]{16,}"),
        f"preloop_{REDACTED}",
    ),
]

# Credentials embedded in a URL's userinfo section:
#   https://user:token@host/path   ->  https://user:[REDACTED]@host/path
#   https://github_pat_xxx@host/p  ->  https://[REDACTED]@host/path
# The userinfo grammar excludes "/" so this cannot run past the authority into
# the path, and it requires a scheme so it does not fire on email addresses.
# The scheme is capped at 64 chars: an unbounded scheme quantifier makes the
# scan quadratic on long runs of scheme-legal characters (every start offset
# rescans to the end of the run looking for "://"), which an agent-controlled
# log line could exploit. No real URI scheme approaches 64 chars.
_URL_USERINFO_WITH_PASSWORD = re.compile(
    r"(?P<scheme>[A-Za-z][A-Za-z0-9+.\-]{0,63}://)"
    r"(?P<user>[^\s:/@]{1,256}):"
    r"(?P<password>[^\s/@]{1,4096})"
    r"(?=@[^\s/@]+)"
)
_URL_USERINFO_TOKEN_ONLY = re.compile(
    r"(?P<scheme>[A-Za-z][A-Za-z0-9+.\-]{0,63}://)"
    r"(?P<user>[^\s:/@]{1,4096})"
    r"(?=@[^\s/@]+)"
)

# Credentials passed as URL query parameters (issue #184), e.g. Gemini's
#   https://generativelanguage.googleapis.com/...?key=AIza...
# or xAI's ?api_key=..., OAuth-style ?access_token=.... The VALUE is redacted
# while the parameter NAME is kept so operators know what to rotate. The
# parameter name must directly follow "?" or "&" so ordinary words ending in
# "key" (sort_key=, monkey=) never match.
_QUERY_PARAM_SECRET = re.compile(
    r"(?P<prefix>[?&])"
    r"(?P<param>(?i:key|api_key|access_token))"
    r"(?P<eq>=)"
    r"(?P<value>[^\s&\"'<>]{1,4096})"
)

# Bearer/PRIVATE-TOKEN style headers, as produced by the PR/MR creation curls.
_AUTH_HEADER_PATTERNS: List[Tuple[str, Pattern[str]]] = [
    (
        "authorization_header",
        re.compile(
            r"(?P<prefix>[Aa]uthorization:\s*(?:[Bb]earer|[Tt]oken|[Bb]asic)\s+)"
            r"(?P<secret>[^\s\"']+)"
        ),
    ),
    (
        "private_token_header",
        re.compile(r"(?P<prefix>PRIVATE-TOKEN:\s*)(?P<secret>[^\s\"']+)"),
    ),
    (
        "private_token_header",
        re.compile(r"(?P<prefix>[Xx]-[Gg]itlab-[Tt]oken:\s*)(?P<secret>[^\s\"']+)"),
    ),
]
# Text an earlier masking pass already wrote. Masking it again is not a new
# secret, so the header rules leave it alone and count nothing.
_EXISTING_MARKERS = frozenset({REDACTED, "***REDACTED***"})

# Usernames that carry no secret on their own; when the userinfo is only one of
# these there is nothing to redact and blanking it would make the log
# needlessly unreadable.
_NON_SECRET_USERINFO = {
    "git",
    "oauth2",
    "gitlab-ci-token",
    "x-access-token",
    "x-oauth-basic",
    "token",
    "user",
    "username",
}
# A userinfo or query value that is only a reference, not a credential.
# `{token}` in `https://x-access-token:{token}@host` is source, not a secret.
_PLACEHOLDER_REFERENCE = re.compile(
    r"^(?:\$\{[A-Za-z_][A-Za-z0-9_]*\}"
    r"|\$[A-Za-z_][A-Za-z0-9_]*"
    r"|\{\{[ \t]*[A-Za-z_][A-Za-z0-9_]*[ \t]*\}\}"
    r"|\{[ \t]*[A-Za-z_][A-Za-z0-9_]*[ \t]*\}"
    r"|%\([A-Za-z_][A-Za-z0-9_]*\)s"
    r"|%s"
    r"|<[A-Za-z_][A-Za-z0-9_]*>)$"
)


def _count(counts: Dict[str, int], rule: str) -> None:
    """Add one match to ``counts[rule]``."""
    counts[rule] = counts.get(rule, 0) + 1


def _is_placeholder_reference(value: str) -> bool:
    """True when the whole value is a format or environment reference."""
    return _PLACEHOLDER_REFERENCE.match(value) is not None


def _redact_url_credentials(text: str, counts: Dict[str, int]) -> str:
    """Blank the userinfo portion of any URL that carries a credential.

    Args:
        text: Text to scrub.
        counts: Rule counts, updated in place under ``url_userinfo``.

    Returns:
        The scrubbed text.
    """

    def _password_sub(match: Match[str]) -> str:
        password = match.group("password")
        if _is_placeholder_reference(password) or password in _EXISTING_MARKERS:
            return match.group(0)
        _count(counts, "url_userinfo")
        return f"{match.group('scheme')}{match.group('user')}:{REDACTED}"

    text = _URL_USERINFO_WITH_PASSWORD.sub(_password_sub, text)

    def _token_only_sub(match: Match[str]) -> str:
        user = match.group("user")
        # Already handled above, or a bare username with no secret in it.
        if (
            user in _EXISTING_MARKERS
            or user.lower() in _NON_SECRET_USERINFO
            or _is_placeholder_reference(user)
        ):
            return match.group(0)
        _count(counts, "url_userinfo")
        return f"{match.group('scheme')}{REDACTED}"

    return _URL_USERINFO_TOKEN_ONLY.sub(_token_only_sub, text)


def _redact_query_param_secrets(text: str, counts: Dict[str, int]) -> str:
    """Blank the value of credential-bearing URL query parameters.

    Args:
        text: Text to scrub.
        counts: Rule counts, updated in place under ``url_query_secret``.

    Returns:
        The scrubbed text.
    """

    def _sub(match: Match[str]) -> str:
        value = match.group("value")
        if _is_placeholder_reference(value) or value in _EXISTING_MARKERS:
            return match.group(0)
        _count(counts, "url_query_secret")
        return (
            f"{match.group('prefix')}{match.group('param')}"
            f"{match.group('eq')}{REDACTED}"
        )

    return _QUERY_PARAM_SECRET.sub(_sub, text)


def scrub_secrets(text: Optional[str]) -> Optional[str]:
    """Return ``text`` with known credential formats replaced by placeholders.

    Order matters: URL userinfo is blanked first so that a token inside a URL
    becomes ``https://[REDACTED]@host/...`` (hiding the fact that a credential
    was present at all in that position), credential query parameters are then
    blanked, and remaining bare tokens elsewhere in the line are replaced by
    their prefix-preserving placeholder.

    ``None`` and empty input are passed through so callers can apply this
    without branching.
    """

    return scrub_with_rule_counts(text)[0] if text else text


def scrub_with_rule_counts(text: str) -> Tuple[str, Dict[str, int]]:
    """Scrub ``text`` like :func:`scrub_secrets` and name every masking.

    Every substitution is counted under the rule that made it
    (``url_userinfo``, ``url_query_secret``, ``authorization_header``,
    ``private_token_header``, ``github_token``, ``sk_key``, ...). A header
    whose value is already a redaction marker is left as it is and not
    counted, so a value another masking pass already hid is not counted twice.

    Args:
        text: Text to scrub.

    Returns:
        The scrubbed text and the per-rule match counts. A rule that matched
        but changed nothing (a placeholder, an existing marker) is not counted.
    """
    counts: Dict[str, int] = {}
    if not text:
        return text, counts
    scrubbed = _redact_url_credentials(text, counts)
    scrubbed = _redact_query_param_secrets(scrubbed, counts)

    for rule, header_pattern in _AUTH_HEADER_PATTERNS:

        def _header_sub(match: Match[str], rule: str = rule) -> str:
            if match.group("secret") in _EXISTING_MARKERS:
                return match.group(0)
            _count(counts, rule)
            return f"{match.group('prefix')}{REDACTED}"

        scrubbed = header_pattern.sub(_header_sub, scrubbed)

    for rule, pattern, replacement in _TOKEN_PATTERNS:
        scrubbed, hits = pattern.subn(replacement, scrubbed)
        if hits:
            counts[rule] = counts.get(rule, 0) + hits

    return scrubbed, counts


def scrub_secret_lines(lines: List[str]) -> List[str]:
    """Scrub a batch of log lines.

    None-safe by design: entries that are ``None`` become ``""`` so callers
    always get back a list of strings.
    """

    return [scrub_secrets(line) or "" for line in lines]


def scrub_structure(data: Any) -> Any:
    """Recursively scrub every string inside a dict/list structure.

    Used as the last gate before log rows are written to the database, so that
    a secret cannot be persisted by a producer that skipped scrubbing at the
    source. Non-string scalars are returned unchanged.
    """

    if isinstance(data, str):
        return scrub_secrets(data)
    if isinstance(data, dict):
        return {key: scrub_structure(value) for key, value in data.items()}
    if isinstance(data, list):
        return [scrub_structure(item) for item in data]
    if isinstance(data, tuple):
        return tuple(scrub_structure(item) for item in data)
    return data

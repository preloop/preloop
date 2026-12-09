"""Display names for machine-local agent installations."""

from preloop.utils.agent_kind import normalize_agent_kind

_KIND_LABELS = {
    "codex": "Codex CLI",
    "openclaw": "OpenClaw",
    "opencode": "OpenCode",
    "geminicli": "Gemini CLI",
    "vscode": "VS Code",
    "deepseek": "DeepSeek Harness",
}


def agent_kind_label(kind: str) -> str:
    """Return the product label used for its default display name."""
    kind = normalize_agent_kind(kind)
    return _KIND_LABELS.get(kind) or " ".join(
        word.upper() if word in {"cli", "ai", "ide"} else word.capitalize()
        for word in kind.split("_")
        if word
    )


def short_hostname(hostname: str | None) -> str | None:
    """Return the lowercase first label of a reported hostname."""
    host = (hostname or "").strip().partition(".")[0].lower()
    return host[:128] or None


def default_agent_name(kind: str, host: str, os_user: str | None = None) -> str:
    """Format a default name within the managed-agent name length limit."""
    name = f"{agent_kind_label(kind)} on {host}"
    if os_user:
        return f"{name} ({os_user[: 252 - len(name)]})"
    return name

"""Retry the npm installs that agent images without a baked CLI run at start."""

# A dependency that is being published answers ETARGET or 404 until the registry
# has all of it, which takes minutes. A broken network or a registry that answers
# 5xx passes too. Anything else (no space, no permission, a bad package) does not.
_PASSING_FAILURES = (
    r"npm (error|ERR!) (network|code (ETARGET|E404|E408|E429|E5[0-9][0-9]|ECONN[A-Z]+"
    r"|E[A-Z]*TIMEDOUT|EAI_AGAIN|ENOTFOUND|ENETUNREACH|EHOSTUNREACH|EPIPE"
    r"|ERR_SOCKET_TIMEOUT)([^A-Z0-9]|$))"
)

# The pauses add up to six minutes. An attempt can also wait for the network
# itself, so no new one starts after that time.
_PAUSES = "5 10 20 40 75 90 120"
_LIMIT_SECONDS = 360

NPM_RETRY_FUNCTION = f"""preloop_retry_npm() {{
    local dir code pause left end=$((SECONDS + {_LIMIT_SECONDS}))
    dir="$(mktemp -d)" || return 1
    for pause in {_PAUSES} last; do
        {{ code=0; "$@" 2>&1 || code=$?; echo "$code" > "$dir/code"; }} | tee "$dir/log"
        code="$(cat "$dir/code")"
        left=$((end - SECONDS))
        if [ "$code" -eq 0 ] || [ "$pause" = last ] || [ "$left" -le 0 ] \\
            || ! grep -Eq '{_PASSING_FAILURES}' "$dir/log"; then
            break
        fi
        [ "$pause" -le "$left" ] || pause=$left
        echo "npm install failed; trying again in $pause seconds"
        sleep "$pause"
        # Do not answer the next attempt from the cached package list.
        local -x npm_config_prefer_online=true
    done
    rm -rf "$dir"
    return "$code"
}}"""


def retried_npm_install(arguments: str) -> str:
    """Shell command for an install that waits out a passing registry failure.

    The caller puts :data:`NPM_RETRY_FUNCTION` earlier in the same bash script.

    Args:
        arguments: Arguments of ``npm install``, already quoted for the shell.

    Returns:
        A command with npm's own output and exit status.
    """
    return f"preloop_retry_npm npm install {arguments}"

"""The Preloop policy hook inside hosted Codex containers.

A private-runner host profile runs Codex with the Preloop ``PreToolUse``
hook, so native shell commands are checked against the account's tool
rules: deny rules block, and an approval-required rule parks the unattended
run (``preloop.services.native_flow_park``). Hosted containers ran Codex
under ``--yolo`` with no hook, so #2137 refused such launches with
``approval_unavailable``.

This block gives the hosted run the same gate. Before Codex starts it:

1. finds the Preloop CLI (``/opt/preloop/bin/preloop`` in the hosted image,
   else ``preloop`` on PATH, else a pinned release verified by SHA-256);
2. writes ``$CODEX_HOME/hooks.json`` with the ``PreToolUse`` hook in
   ``--require-flow-credential`` mode, which reads only the execution's
   runtime credential (``PRELOOP_FLOW_TOKEN``) and fails closed;
3. trusts that hook the way Codex itself does: ``codex app-server``
   ``hooks/list`` reports the hook's ``currentHash`` and the block records it
   under ``[hooks.state]`` in the container's own ``config.toml`` (the
   container is single-use and its configuration is ours to write);
4. re-reads ``hooks/list`` and requires the hook to be enabled and trusted.

The read-only sandbox (``agent_config.sandbox_type: read-only``) is untouched:
it disables the shell tool, so it has no native commands to gate and no hook
is installed there. A ``publication_mode: read_only`` review in the default
``exec`` sandbox gets the hook like any other hosted run.

When any native deny or approval-required rule applies to the flow, a hook
that could not be installed fails the run before Codex starts with
``approval_unavailable`` instead of running those commands ungated. With no
native rule a missing hook is logged and the run continues as before.
"""

from __future__ import annotations

import inspect
import re
import shlex

#: Pinned Preloop CLI release used when the image does not ship the CLI.
#: 0.17.1 has ``permission-hook --require-flow-credential`` and
#: ``--hook-event PreToolUse``.
HOOK_CLI_VERSION = "0.17.1"
HOOK_CLI_SHA256 = {
    "amd64": "1d1317990a4111578f3f3a9064cee80ec2c79007abc186ca9db8be662829aac6",
    "arm64": "a2abb797413260e9253484c99e4ca3d93d0cf433e949357f21e28134cd5361b0",
}
#: Where the hosted image installs the CLI (environments/universal/Dockerfile).
IMAGE_CLI_PATH = "/opt/preloop/bin/preloop"

#: Log line printed once the hook is installed and trusted.
HOOK_READY_LINE = "PRELOOP_NATIVE_HOOK ready"

_TRUST_SCRIPT = r"""
import json, os, subprocess, sys, threading
cmd, feedback = sys.argv[1:3]
home = os.environ.get("CODEX_HOME") or os.path.expanduser("~/.codex")
cwd = os.getcwd()
def hooks():
    p = subprocess.Popen(["codex", "app-server"], stdin=subprocess.PIPE,
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, cwd=cwd)
    timer = threading.Timer(30, p.kill); timer.start()
    try:
        def send(m):
            p.stdin.write(json.dumps(m) + "\n"); p.stdin.flush()
        send({"id": 1, "method": "initialize", "params": {"clientInfo":
            {"name": "preloop-hosted-hook", "version": "1"},
            "capabilities": {"experimentalApi": True}}})
        for line in p.stdout:
            m = json.loads(line)
            if m.get("id") == 1:
                send({"method": "initialized"})
                send({"id": 2, "method": "hooks/list", "params": {"cwds": [cwd]}})
            elif m.get("id") == 2:
                if m.get("error"):
                    return []
                data = (m.get("result") or {}).get("data") or []
                return [h for d in data for h in (d.get("hooks") or [])]
        return []
    finally:
        timer.cancel(); p.kill()
def find(rows, event, command):
    return [h for h in rows if command and str(h.get("eventName", "")).lower() == event
        and h.get("command") == command and h.get("enabled") and not h.get("async")]
def trusted(h):
    return h.get("trustStatus") in ("trusted", "managed")
rows = hooks()
policy = find(rows, "pretooluse", cmd)
if not policy:
    sys.exit("hook not listed by codex hooks/list")
pending = [h for h in policy + find(rows, "posttooluse", feedback) if not trusted(h)]
if pending:
    with open(os.path.join(home, "config.toml"), "a") as f:
        for h in pending:
            f.write("\n[hooks.state.%s]\ntrusted_hash = %s\n"
                % (json.dumps(h["key"]), json.dumps(h["currentHash"])))
    rows = hooks()
    policy = find(rows, "pretooluse", cmd)
if not policy or not all(map(trusted, policy)):
    sys.exit("hook not trusted")
if feedback and not any(map(trusted, find(rows, "posttooluse", feedback))):
    print("Preloop inspection feedback unavailable")
"""


# This advisory hook never grants permission or supplies inspection evidence.
# Use the actual command, never text echoed in the tool output. One atomic
# marker bounds feedback even when the first shell calls run in parallel.
_FEEDBACK = r"""
import os, sys
try:
    os.mkdir(__file__ + ".checked")
except OSError:
    sys.exit(0)
try:
    event = json.load(sys.stdin)
    command = event["tool_input"]["command"]
except (KeyError, TypeError, ValueError):
    sys.exit(0)
notes = []
if not command_reads_change(command, **target):
    notes.append(
        "Preloop could not verify this command as an inspection of the bound change. "
        "Before continuing, run this standalone command and read its output: "
        "git diff " + target["base"] + "..." + target["head"] +
        "\nUse the literal commit IDs without a pipe, variable assignment or HEAD."
    )
# Count suffixes only. Paths can contain untrusted instructions. A deletion
# or rename also appears in the diff, so never assume a file exists at HEAD.
pdfs = sum(path.lower().endswith(".pdf") for path in target["files"])
bins = sum(path.lower().endswith(".bin") for path in target["files"])
if pdfs or bins:
    notes.append(
        f"Changed PDF paths: {pdfs}. Changed .bin binary paths: {bins}. "
        "Plan required checks early alongside the source review. Respect the "
        "flow's scope, permissions and exceptions. Check change types first."
    )
    if pdfs:
        notes.append(
            "For required PDF layout checks, text extraction alone is insufficient. "
            "If permitted, use pdfinfo for page counts, render pages in bounded "
            "batches with pdftoppm in a temporary directory, then inspect the "
            "rendered pages with view_image if available. Track pages covered."
        )
    if bins:
        notes.append(
            "For binaries, distinguish digest or header checks from signature "
            "verification and functional correctness. Use only permitted static "
            "checks and trusted verification material. Never execute the binaries. "
            "When all required checks are complete, report findings normally "
            "and list unverified out-of-scope release checks as limitations."
        )
    notes.append(
        "If required checks remain incomplete, report the gap, the reason and "
        "provisional findings using the flow's failure format. Do not claim a pass."
    )
if notes:
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PostToolUse",
        "additionalContext": "\n".join(notes)
    }}))
"""

_FEEDBACK_CMD = 'python3 -I -S "$CODEX_HOME/preloop-review.py"'


def _feedback_setup(inspection: tuple[str, str, str] | None) -> str:
    """Snapshot the checkout before the agent starts. Never run Git from the hook."""
    if not inspection:
        return ""
    root, base, head = inspection
    if not all(
        re.fullmatch(r"[a-fA-F0-9]{40}|[a-fA-F0-9]{64}", sha) for sha in (base, head)
    ):
        return ""
    from preloop.services import review_inspection

    source = inspect.getsource(review_inspection)
    args = " ".join(map(shlex.quote, (root, base, head)))
    return rf"""
if python3 -I -S - {args} <<'PL_FEEDBACK'
import os, subprocess, sys
root, base, head = sys.argv[1:]
def git(*args):
    return subprocess.check_output(["git", "-C", root, *args], timeout=5,
                                   stderr=subprocess.DEVNULL).decode()
try:
    merge_base = git("merge-base", base, head).strip()
    files = git("diff", "--no-renames", "--name-only", "-z", merge_base, head, "--").split("\0")
    target = dict(root=root, base=base, head=head, merge_base=merge_base, files=files)
    with open(os.path.join(os.environ["CODEX_HOME"], "preloop-review.py"), "x") as f:
        f.write({source!r})
        f.write("\ntarget = " + ascii(target) + "\n")
        f.write({_FEEDBACK!r})
except (OSError, UnicodeError, subprocess.SubprocessError):
    sys.exit(1)
PL_FEEDBACK
then
    _pl_feedback={shlex.quote(_FEEDBACK_CMD)}
else
    echo "WARNING: Preloop inspection feedback unavailable"
fi
"""


def codex_native_hook_block(
    *, required: bool, inspection: tuple[str, str, str] | None = None
) -> str:
    """Shell that installs and trusts the Preloop hook before Codex starts.

    Must run after ``config.toml`` is written and before ``codex exec``.

    Args:
        required: A native deny or approval-required rule applies to the
            flow, so a missing hook fails the run with ``approval_unavailable``.
        inspection: Optional checkout root and bound revisions for early feedback.

    Returns:
        A bash fragment.
    """
    amd64 = HOOK_CLI_SHA256["amd64"]
    arm64 = HOOK_CLI_SHA256["arm64"]
    trust = shlex.quote(_TRUST_SCRIPT)
    return f"""
# ============================================================
# Preloop native command policy (PreToolUse hook)
# ============================================================
_pl_hook_required={1 if required else 0}
_pl_hook_error=""
export PRELOOP_FLOW_TOKEN="${{PRELOOP_API_TOKEN:-}}"
export PRELOOP_FLOW_API_URL="${{PRELOOP_FLOW_API_URL:-${{PRELOOP_MCP_URL%/mcp/v1}}}}"
_pl_cli=""
if [ -x {IMAGE_CLI_PATH} ]; then
    _pl_cli={IMAGE_CLI_PATH}
elif command -v preloop >/dev/null 2>&1; then
    _pl_cli="$(command -v preloop)"
else
    case "$(uname -m)" in
        x86_64|amd64) _pl_arch=amd64; _pl_sum={amd64} ;;
        aarch64|arm64) _pl_arch=arm64; _pl_sum={arm64} ;;
        *) _pl_arch="" ;;
    esac
    if [ -n "$_pl_arch" ]; then
        mkdir -p "$HOME/.preloop-hook"
        if curl -fsSL --retry 2 -o "$HOME/.preloop-hook/preloop" \\
            "https://github.com/preloop/preloop/releases/download/v{HOOK_CLI_VERSION}/preloop-linux-$_pl_arch" \\
            && echo "$_pl_sum  $HOME/.preloop-hook/preloop" | sha256sum -c - >/dev/null 2>&1; then
            chmod 755 "$HOME/.preloop-hook/preloop"
            _pl_cli="$HOME/.preloop-hook/preloop"
        else
            rm -f "$HOME/.preloop-hook/preloop"
            _pl_hook_error="the pinned Preloop CLI {HOOK_CLI_VERSION} could not be downloaded and verified"
        fi
    else
        _pl_hook_error="no Preloop CLI build for $(uname -m)"
    fi
fi
if [ -n "$_pl_cli" ] && [ -z "$PRELOOP_FLOW_TOKEN" ]; then
    _pl_hook_error="the execution has no runtime credential for the hook"
fi
if [ -n "$_pl_cli" ] && [ -z "$_pl_hook_error" ] && ! command -v python3 >/dev/null 2>&1; then
    _pl_hook_error="python3 is not available to register the hook with Codex"
fi
if [ -n "$_pl_cli" ] && [ -z "$_pl_hook_error" ]; then
    _pl_hook_cmd="'$_pl_cli' agents permission-hook --source codex_cli --hook-event PreToolUse --require-flow-credential"
    # 330 s is ample: the hook never waits for a human here. The runtime
    # credential names this execution, so an approval-required command parks
    # the run and the hook answers at once (#2137); the decision is applied
    # on resume, not inside this hook call.
    _pl_feedback=""
{_feedback_setup(inspection)}    python3 - "$_pl_hook_cmd" "$_pl_feedback" > "$CODEX_HOME/hooks.json" <<'PL_HOOKS'
import json, sys
hooks = {{"PreToolUse": [{{"matcher": "*", "hooks": [
    {{"type": "command", "command": sys.argv[1], "timeout": 330}}]}}]}}
if sys.argv[2]:
    hooks["PostToolUse"] = [{{"matcher": "Bash", "hooks": [
        {{"type": "command", "command": sys.argv[2], "timeout": 5}}]}}]
print(json.dumps({{"hooks": hooks}}))
PL_HOOKS
    # Commands the agent runs must not see the runtime credential (under
    # either name); Codex hands its own environment to hooks and MCP
    # servers, not this table.
    printf '\\n[shell_environment_policy.set]\\nPRELOOP_FLOW_TOKEN = ""\\nPRELOOP_API_TOKEN = ""\\n' >> "$CODEX_HOME/config.toml"
    if _pl_trust_out="$(python3 -c {trust} "$_pl_hook_cmd" "$_pl_feedback" 2>&1)"; then
        echo "{HOOK_READY_LINE}"
        if [ "$_pl_trust_out" = "Preloop inspection feedback unavailable" ]; then
            echo "WARNING: Preloop inspection feedback unavailable"
        fi
    else
        _pl_hook_error="Codex did not accept the Preloop hook ($_pl_trust_out)"
    fi
fi
if [ -n "$_pl_hook_error" ]; then
    if [ "$_pl_hook_required" = "1" ]; then
        echo "approval_unavailable: native command rules (deny or require approval) apply to this flow and the Preloop command hook could not be installed: $_pl_hook_error. The run was refused instead of running those commands ungated."
        echo "PRELOOP_SETUP_FAILED approval_unavailable"
        exit 78
    fi
    echo "WARNING: Preloop native command hook not installed: $_pl_hook_error; tool rules are not applied to native commands in this run"
fi
"""


#: The unprivileged user hosted Codex runs as (environments/universal/Dockerfile).
AGENT_USER = "preloop-agent"
#: Root-owned launcher the run writes once the agent user is set up.
AGENT_LAUNCHER_PATH = "/usr/local/libexec/preloop-as-agent"
#: Log line naming the user Codex runs as.
AGENT_USER_LINE = "PRELOOP_AGENT_USER"

#: Files in ``$CODEX_HOME`` that stay root-owned and read-only to the agent:
#: everything Codex reads its configuration, hooks, trust state and
#: credentials from. Codex's own runtime state (sessions, logs, sqlite
#: databases) is handed to the agent user.
LOCKED_CODEX_FILES = (
    "config.toml",
    "hooks.json",
    "preloop-review.py",
    "auth.json",
    "managed_config.toml",
    "requirements.toml",
    "preloop-models.json",
    "preloop-browser-mcp.toml",
    "AGENTS.md",
    "AGENTS.override.md",
)
_LOCKED_CODEX_FILES = " ".join(LOCKED_CODEX_FILES)

#: Environment variables the launcher removes before Codex starts (shell
#: ``case`` patterns). They carry credentials for root's own steps (clone and
#: publication, checkpoints, evidence and session uploads) or root's git
#: overrides; Codex passes its environment to the commands it runs.
#: Codex keeps its model key and the runtime credential (its MCP bearer and
#: the hook's flow credential).
LAUNCHER_DROPPED_ENV = (
    "MCP_CONFIG_JSON",
    "PRELOOP_API_TOKEN",
    "PRELOOP_API_KEY",
    "PRELOOP_GIT_*",
    "PRELOOP_PUBLICATION_*",
    "PRELOOP_CHECKPOINT_*",
    "PRELOOP_EVIDENCE_*",
    "PRELOOP_NATIVE_SESSION_*",
    "PRELOOP_MODEL_GATEWAY_TOKEN",
    "*_PUT_TOKEN*",
    "*CAPABILITY*",
    "GIT_CONFIG_*",
)

# Written to AGENT_LAUNCHER_PATH. The values in angle brackets are filled in
# by the block below.
_LAUNCHER = r"""#!/bin/bash
# Runs a command as the unprivileged Codex agent user (written per run).
for _pl_v in $(compgen -e); do
    case "$_pl_v" in <DROPPED>) unset "$_pl_v" ;; esac
done
unset _pl_v
export HOME=<HOME> USER=<USER> LOGNAME=<USER> CODEX_HOME=<CODEX_HOME>
export RUSTUP_HOME="${RUSTUP_HOME:-/root/.rustup}"
export CARGO_HOME="$HOME/.cargo" GOPATH="$HOME/go" GOBIN="$HOME/go/bin"
export PATH="$HOME/.local/bin:$HOME/.cargo/bin:$HOME/go/bin:$PATH"
# Through env: a binary that setpriv itself executes stays dumpable even when
# it is unreadable; one executed after the drop is not (checked in
# test_codex_agent_user_container.py).
# Hosted pods lack CAP_SETPCAP, so changing the bounding set fails.
# Changing uid clears permitted/effective caps. Clear the inheritable and
# ambient sets too and prevent exec from acquiring any new privileges.
exec setpriv --reuid=<USER> --regid=<USER> --init-groups --no-new-privs \
    --inh-caps=-all --ambient-caps=-all -- /usr/bin/env -- "$@"
""".replace("<DROPPED>", "|".join(LAUNCHER_DROPPED_ENV))

#: ``preloop.agents.cli_session.SESSION_PACK_ROOT``; repeated here so this
#: module loads on its own (the image workflow's container test).
SESSION_PACK_ROOT = "/workspace/.preloop-agent-session"

#: Root-only directory holding each repository's git config from before the
#: agent ran, restored by :func:`codex_reclaim_workspace_block`.
_GIT_CONFIG_SAVE_DIR = "/run/preloop-git-config"


def codex_agent_user_block() -> str:
    """Shell that drops Codex to the unprivileged agent user.

    Runs as root after ``config.toml``, ``hooks.json`` and the hook trust
    state are written (:func:`codex_native_hook_block`) and before
    ``codex exec``. It leaves those files and the hook CLI root-owned and
    read-only to the agent user, makes ``$CODEX_HOME`` a sticky directory
    so the agent can add sessions and logs but cannot replace or remove the
    files root wrote, hands the workspace and the agent's home to the agent
    user, and writes :data:`AGENT_LAUNCHER_PATH`. Every ``codex`` launch
    is prefixed with ``$PRELOOP_AS_AGENT``.

    The ``node`` binary and the native ``codex`` binary are made
    execute-only (0711). The kernel marks a process that runs an
    unreadable binary as not dumpable, so ``/proc/<pid>/environ`` of Codex
    and of the hook CLI is not readable by commands the agent runs as the
    same user. That keeps the runtime credential, which Codex holds for its
    MCP connection and passes to the hook, out of reach of shell commands;
    Codex already removes it from the environment it gives them.

    An image without the agent user, a container that is not root, or a
    missing ``setpriv`` keeps the earlier behaviour (Codex runs as the
    container user) and logs why.

    Returns:
        A bash fragment that sets ``PRELOOP_AS_AGENT``.
    """
    launcher = shlex.quote(_LAUNCHER)
    return f"""
# ============================================================
# Run Codex as the unprivileged agent user
# ============================================================
PRELOOP_AS_AGENT=""
_pl_agent_error=""
rm -f {AGENT_LAUNCHER_PATH} 2>/dev/null || true
if [ "$(id -u)" != "0" ]; then
    _pl_agent_error="the container does not run as root"
elif ! id -u {AGENT_USER} >/dev/null 2>&1; then
    _pl_agent_error="the image has no {AGENT_USER} user"
elif ! command -v setpriv >/dev/null 2>&1; then
    _pl_agent_error="setpriv is not available"
fi
_pl_codex_parent="$(dirname "$CODEX_HOME")"
if [ -z "$_pl_agent_error" ] && {{ [ "$(stat -c %u "$_pl_codex_parent")" != "0" ] \\
    || [ -n "$(find "$_pl_codex_parent" -maxdepth 0 -perm /022)" ]; }}; then
    _pl_agent_error="$_pl_codex_parent is writable by other users"
fi
if [ -z "$_pl_agent_error" ]; then
    _pl_agent_home="$(getent passwd {AGENT_USER} | cut -d: -f6)"
    _pl_agent_home="${{_pl_agent_home:-/home/{AGENT_USER}}}"
    mkdir -p "$_pl_agent_home"
    if [ -f /root/.gitconfig ]; then cp /root/.gitconfig "$_pl_agent_home/.gitconfig"; fi
    chown -R {AGENT_USER}:{AGENT_USER} "$_pl_agent_home"
    # The base image keeps its toolchains under /root: traverse, not list.
    chmod 0711 /root
    # Keep each repository's git config from before the agent runs; root
    # restores it before its own post-run git steps.
    rm -rf {_GIT_CONFIG_SAVE_DIR}
    install -d -m 0700 {_GIT_CONFIG_SAVE_DIR}
    : > {_GIT_CONFIG_SAVE_DIR}/repos
    _pl_n=0
    while IFS= read -r -d '' _pl_gitdir; do
        if [ -f "$_pl_gitdir/config" ]; then
            _pl_gitdir="$(readlink -f "$_pl_gitdir")"
            _pl_n=$((_pl_n + 1))
            cp "$_pl_gitdir/config" "{_GIT_CONFIG_SAVE_DIR}/$_pl_n"
            printf '%s\t%s\n' "$_pl_n" "$_pl_gitdir" >> {_GIT_CONFIG_SAVE_DIR}/repos
        fi
    done < <(find /workspace "$PWD" -maxdepth 4 -name .git -type d -prune -print0 2>/dev/null | sort -zu)
    # The workspace (and a working directory outside it) belongs to the agent.
    if [ -d /workspace ]; then chown -R {AGENT_USER}:{AGENT_USER} /workspace; fi
    case "$PWD" in
        /|/workspace|/workspace/*|/root|/root/*|/opt|/opt/*|/usr|/usr/*|/etc|/etc/*|/bin|/bin/*|/sbin|/sbin/*|/lib*|/var|/var/*|/proc*|/sys*|/dev*|/boot*) ;;
        *) chown -R {AGENT_USER}:{AGENT_USER} "$PWD" ;;
    esac
    # Same git access as before: the agent's own fetches use the clone store.
    if [ -f /tmp/.preloop-git-credentials ]; then
        chown {AGENT_USER} /tmp/.preloop-git-credentials
    fi
    # $CODEX_HOME: root-owned and sticky. The agent may add files and owns
    # the subdirectories (sessions, logs); config.toml, hooks.json and the
    # rest of what root wrote stay root-owned, read-only to the agent, and
    # cannot be removed or renamed by it.
    # Empty managed layers stop the agent from adding its own.
    mkdir -p "$CODEX_HOME/sessions"
    for _pl_f in managed_config.toml requirements.toml; do
        [ -e "$CODEX_HOME/$_pl_f" ] || : > "$CODEX_HOME/$_pl_f"
    done
    chown -R {AGENT_USER}:{AGENT_USER} "$CODEX_HOME"
    for _pl_f in {_LOCKED_CODEX_FILES}; do
        if [ -e "$CODEX_HOME/$_pl_f" ] || [ -L "$CODEX_HOME/$_pl_f" ]; then
            chown -h root:{AGENT_USER} "$CODEX_HOME/$_pl_f"
            [ -L "$CODEX_HOME/$_pl_f" ] || chmod 0640 "$CODEX_HOME/$_pl_f"
        fi
    done
    chown root:{AGENT_USER} "$CODEX_HOME"
    chmod 1770 "$CODEX_HOME"
    # The hook CLI and the binaries that hold the runtime credential (node
    # and every executable Codex ships, such as its code-mode host) are
    # root-owned and execute-only: not writable, and not dumpable when run.
    for _pl_bin in "${{_pl_cli:-}}" "$(command -v node 2>/dev/null || true)"; do
        [ -n "$_pl_bin" ] || continue
        _pl_bin="$(readlink -f "$_pl_bin")"
        if [ -f "$_pl_bin" ]; then chown root:root "$_pl_bin"; chmod 0711 "$_pl_bin"; fi
    done
    _pl_npm_root="$(npm root -g 2>/dev/null || true)"
    if [ -n "$_pl_npm_root" ] && [ -d "$_pl_npm_root/@openai" ]; then
        while IFS= read -r -d '' _pl_bin; do
            if [ "$(head -c 4 "$_pl_bin" | od -An -c | tr -d ' ')" = "177ELF" ]; then
                chmod 0711 "$_pl_bin"
            fi
        done < <(find -L "$_pl_npm_root/@openai" -type f -perm -u+x -print0 2>/dev/null)
    fi
    mkdir -p "$(dirname {AGENT_LAUNCHER_PATH})"
    printf '%s' {launcher} \\
        | sed -e "s|<HOME>|$_pl_agent_home|g" -e "s|<USER>|{AGENT_USER}|g" \\
            -e "s|<CODEX_HOME>|$CODEX_HOME|g" > {AGENT_LAUNCHER_PATH}
    chown root:root {AGENT_LAUNCHER_PATH}
    chmod 0755 {AGENT_LAUNCHER_PATH}
    if {AGENT_LAUNCHER_PATH} true; then
        PRELOOP_AS_AGENT={AGENT_LAUNCHER_PATH}
    else
        rm -f {AGENT_LAUNCHER_PATH}
        # Workspace ownership has changed. Never start Codex as root here.
        echo "PRELOOP_SETUP_FAILED agent_user_switch_failed"
        exit 78
    fi
fi
if [ -n "$PRELOOP_AS_AGENT" ]; then
    echo "{AGENT_USER_LINE} {AGENT_USER}"
else
    echo "{AGENT_USER_LINE} $(id -un 2>/dev/null || id -u) ($_pl_agent_error; Codex can change its own hook configuration in this run)"
fi
"""


def codex_reclaim_workspace_block() -> str:
    """Shell that takes the workspace back from the agent user.

    Runs as root after the last Codex round and before root's own post-run
    steps (session upload, push and pull request). The agent owned the
    workspace, including ``.git``, so it could have planted git hooks or
    configuration (``core.hooksPath``, ``core.fsmonitor``, filter drivers,
    credential helpers, a ``commondir`` redirect) that root's git would run.
    The agent could also have left links for root's session pack to write
    through. This block stops every agent process, gives the workspace and
    ``$CODEX_HOME`` back to root, removes links at the top of
    ``$CODEX_HOME``, recreates :data:`SESSION_PACK_ROOT` as a root-only
    directory, restores each repository's git config saved before the agent
    ran, removes hooks and the files that can redirect or extend the
    configuration, and exports ``core.hooksPath=/dev/null`` and
    ``core.fsmonitor=false`` for root's later git commands. If a repository
    path or its ``.git`` no longer resolves to itself (the agent replaced it
    with a link or a file), the run stops with ``PRELOOP_SETUP_FAILED
    agent_workspace_tampered`` before root's steps run. Idempotent; does
    nothing when Codex did not run as the agent user.

    Returns:
        A bash fragment.
    """
    return f"""
# ============================================================
# Take the workspace back from the agent user
# ============================================================
if [ -n "${{PRELOOP_AS_AGENT:-}}" ]; then
    # The hosted root process lacks CAP_KILL. Signal as the process owner.
    "$PRELOOP_AS_AGENT" /usr/bin/pkill -KILL -u {AGENT_USER} 2>/dev/null || true
    sleep 1
    "$PRELOOP_AS_AGENT" /usr/bin/pkill -KILL -u {AGENT_USER} 2>/dev/null || true
    if [ -d /workspace ]; then chown -R root:root /workspace; fi
    find "$CODEX_HOME" -mindepth 1 -maxdepth 1 -type l -exec rm -f {{}} +
    chown -R root:root "$CODEX_HOME"
    rm -rf {SESSION_PACK_ROOT}
    install -d -m 0700 {SESSION_PACK_ROOT}
    case "$PWD" in
        /|/workspace|/workspace/*|/root|/root/*|/opt|/opt/*|/usr|/usr/*|/etc|/etc/*|/bin|/bin/*|/sbin|/sbin/*|/lib*|/var|/var/*|/proc*|/sys*|/dev*|/boot*) ;;
        *) chown -R root:root "$PWD" ;;
    esac
    while IFS=$'\t' read -r _pl_n _pl_gitdir; do
        [ -n "$_pl_gitdir" ] || continue
        if [ ! -d "$_pl_gitdir" ] \
            || [ "$(readlink -f "$_pl_gitdir")" != "$_pl_gitdir" ]; then
            echo "agent_workspace_tampered: $_pl_gitdir was replaced during the run"
            echo "PRELOOP_SETUP_FAILED agent_workspace_tampered"
            exit 1
        fi
        # Remove, never write through: any entry may be a link the agent left.
        rm -rf "$_pl_gitdir/config" "$_pl_gitdir/hooks"
        cp "{_GIT_CONFIG_SAVE_DIR}/$_pl_n" "$_pl_gitdir/config"
        mkdir -p "$_pl_gitdir/hooks"
        rm -f "$_pl_gitdir/commondir" "$_pl_gitdir/config.worktree"
        if [ -L "$_pl_gitdir/info" ]; then
            rm -f "$_pl_gitdir/info"
        else
            rm -f "$_pl_gitdir/info/attributes"
        fi
    done < {_GIT_CONFIG_SAVE_DIR}/repos
    export GIT_CONFIG_COUNT=2
    export GIT_CONFIG_KEY_0=core.hooksPath GIT_CONFIG_VALUE_0=/dev/null
    export GIT_CONFIG_KEY_1=core.fsmonitor GIT_CONFIG_VALUE_1=false
    echo "{AGENT_USER_LINE} workspace returned to root"
fi
"""

#!/bin/sh
# The POSIX arm of the hook command. Windows always uses the same PowerShell
# implementation, including when Claude Code launches the hook with Git Bash.
case "$(uname -s)" in
MSYS* | MINGW* | CYGWIN*)
	CLAUDE_PLUGIN_ROOT=$(cygpath -aw "$CLAUDE_PLUGIN_ROOT") || exit 1
	if [ -n "${HOME:-}" ]; then
		HOME=$(cygpath -aw "$HOME") || exit 1
		export HOME
	fi
	PRELOOP_HOOK_SCRIPT="$CLAUDE_PLUGIN_ROOT/scripts/$1.ps1"
	PRELOOP_HOOK_EVENT=${2:-}
	MSYS2_ARG_CONV_EXCL='*'
	export PRELOOP_HOOK_SCRIPT PRELOOP_HOOK_EVENT CLAUDE_PLUGIN_ROOT MSYS2_ARG_CONV_EXCL
	# shellcheck disable=SC2016 # The script is expanded by PowerShell.
	exec powershell.exe -NoProfile -NonInteractive -Command '
		$hook = [scriptblock]::Create([IO.File]::ReadAllText($env:PRELOOP_HOOK_SCRIPT))
		if ($env:PRELOOP_HOOK_EVENT) { & $hook $env:PRELOOP_HOOK_EVENT } else { & $hook }
		exit $LASTEXITCODE'
	;;
esac

script=$1
shift
exec sh "${CLAUDE_PLUGIN_ROOT}/scripts/$script.sh" "$@"

#!/bin/sh
# Fail unless every place that carries the plugin version agrees: both
# plugin.json files, both marketplace entries, lib.sh and lib.ps1. Takes a
# built marketplace directory (default: the source tree).
set -eu
root=${1:-$(cd "$(dirname "$0")/.." && pwd)}
if [ -f "$root/.claude-plugin/marketplace.json" ]; then
	market="$root/.claude-plugin/marketplace.json"
else
	market="$root/marketplace.json"
fi
versions=$(
	{
		for p in preloop preloop-strict; do
			sed -n 's/^  "version": "\(.*\)",*$/\1/p' "$root/plugins/$p/.claude-plugin/plugin.json"
		done
		sed -n 's/^ *"version": "\(.*\)",*$/\1/p' "$market"
		sed -n 's/^PRELOOP_PLUGIN_VERSION="\(.*\)"$/\1/p' "$root/plugins/preloop/scripts/lib.sh"
		sed -n "s/^\$script:PluginVersion = '\(.*\)'.*$/\1/p" "$root/plugins/preloop/scripts/lib.ps1"
	} | sort -u
)
count=$(printf '%s\n' "$versions" | grep -c .)
if [ "$count" -ne 1 ]; then
	echo "plugin versions disagree: $(printf '%s' "$versions" | tr '\n' ' ')" >&2
	exit 1
fi
echo "plugin version $versions"

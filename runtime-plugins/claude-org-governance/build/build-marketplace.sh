#!/bin/sh
# Assemble the public marketplace repository (preloop/claude-plugins) from
# this directory into $1. The strict plugin gets its own copy of the scripts so
# each plugin directory is self-contained when Claude Code caches it.
set -eu
src=$(cd "$(dirname "$0")/.." && pwd)
out=${1:?usage: build-marketplace.sh <output dir>}
rm -rf "$out/.claude-plugin" "$out/plugins"
mkdir -p "$out/.claude-plugin" "$out/plugins"
cp "$src/marketplace.json" "$out/.claude-plugin/marketplace.json"
cp -R "$src/plugins/preloop" "$out/plugins/preloop"
cp -R "$src/plugins/preloop-strict" "$out/plugins/preloop-strict"
cp -R "$src/plugins/preloop/scripts" "$out/plugins/preloop-strict/scripts"
cp "$src/marketplace-README.md" "$out/README.md"
cp "$src/../../LICENSE" "$out/LICENSE"
chmod 755 "$out"/plugins/*/scripts/*.sh

#!/usr/bin/env bash
# Keep the workflow entry point usable on private hosts without the gh CLI.
set -euo pipefail
exec python3 "$(dirname "$0")/pick_runners.py"

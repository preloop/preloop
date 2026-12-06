#!/usr/bin/env bash
set -euo pipefail

env -i PATH="$PATH" HOME="$HOME" PRELOOP_DISABLE_TELEMETRY=true \
    PYTHONDONTWRITEBYTECODE=1 python3 "$(dirname "$0")/test_watchdog.py"

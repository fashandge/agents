#!/bin/bash
# Mac-side wake-ups for an interactive Codex orchestrator in Herdr.
set -euo pipefail
exec "${SPAWN_PYTHON:-/opt/homebrew/Caskroom/miniconda/base/envs/ml/bin/python}" -m agents.orchestration.codex_wake "$@"

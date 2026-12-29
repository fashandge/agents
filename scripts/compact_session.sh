#!/bin/bash
# Have a Claude Code session in a herdr pane compact itself, and say whether it did.
set -euo pipefail

if [ -n "${SPAWN_PYTHON:-}" ]; then
  spawn_python=$SPAWN_PYTHON
elif [ -x /opt/homebrew/Caskroom/miniconda/base/envs/ml/bin/python ]; then
  spawn_python=/opt/homebrew/Caskroom/miniconda/base/envs/ml/bin/python
elif [ -x "${HOME:?}/miniforge3/envs/ml/bin/python" ]; then
  spawn_python="$HOME/miniforge3/envs/ml/bin/python"
else
  spawn_python=python3
fi

exec "$spawn_python" -m agents.orchestration.compact_session "$@"

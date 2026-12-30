#!/bin/bash
# Keep one orchestrator for a roadmap run, and wake it when herdr resumed its session in a new process.
set -euo pipefail

# A timer calls "wake" every few minutes: with no record there is nothing to do, and no Python is started.
if [ "${1:-}" = wake ]; then
  records="${AGENTS_STATE_DIR:-${HOME:?}/.local/state/agents}/roadmap_run"
  compgen -G "$records/*.json" >/dev/null || exit 0
fi

if [ -n "${SPAWN_PYTHON:-}" ]; then
  spawn_python=$SPAWN_PYTHON
elif [ -x /opt/homebrew/Caskroom/miniconda/base/envs/ml/bin/python ]; then
  spawn_python=/opt/homebrew/Caskroom/miniconda/base/envs/ml/bin/python
elif [ -x "${HOME:?}/miniforge3/envs/ml/bin/python" ]; then
  spawn_python="$HOME/miniforge3/envs/ml/bin/python"
else
  spawn_python=python3
fi

exec "$spawn_python" -m agents.orchestration.roadmap_run "$@"

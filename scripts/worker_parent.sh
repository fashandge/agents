#!/bin/bash
set -euo pipefail
interpreter=/opt/homebrew/Caskroom/miniconda/base/envs/ml/bin/python
if [[ ! -x "$interpreter" ]]; then
    interpreter="$HOME/miniforge3/envs/ml/bin/python"
fi
exec "${SPAWN_PYTHON:-$interpreter}" -m agents.orchestration.worker_parent "$@"

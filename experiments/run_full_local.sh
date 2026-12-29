#!/usr/bin/env bash
# Run from any directory on the Mac; no private credentials sourced.
set -euo pipefail
umask 077
cd "$(dirname "$0")/.."
export MLFLOW_DISABLE_TELEMETRY=true DO_NOT_TRACK=1 MLFLOW_DISABLE_AGENT_HINT=1
unset UPSTOX_ANALYTICS_TOKEN UPSTOX_SANDBOX_ACCESS_TOKEN UPSTOX_ACCESS_TOKEN TM_LIVE_TOKEN TM_ACCOUNT TM_ALGO_NAME || true
PY=""
for candidate in python3.12 python3.11 python3; do
  if command -v "$candidate" >/dev/null && "$candidate" -c 'import sys; assert sys.version_info[:2] in [(3,11),(3,12)]' 2>/dev/null; then
    PY="$candidate"; break
  fi
done
if [ -z "$PY" ]; then
  printf 'Python 3.11 or 3.12 is required. Install it first, then rerun.\n' >&2
  exit 2
fi
VENV=".venv-abc100"
if [ ! -x "$VENV/bin/python" ]; then "$PY" -m venv "$VENV"; fi
"$VENV/bin/python" -m pip install -r requirements-experiments.txt -r requirements-intraday.txt
export OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1
exec "$VENV/bin/python" -m experiments.full_local "$@"

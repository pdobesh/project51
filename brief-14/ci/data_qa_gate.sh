#!/usr/bin/env bash
# The gate of the suite data_qa: a required check that replays the recorded evaluation (Brief 14, PLAN.md B7).
#
#   bash ci/data_qa_gate.sh                 install the pinned packages into build/gate-venv, then check
#   bash ci/data_qa_gate.sh --no-install    check with the python on PATH (or in $PYTHON)
#
# Runs on ubuntu-24.04 with Python 3.12, from any directory, on every pull request: no path filter, because a
# required check that does not start blocks the merge. No AWS access and no secret (docs/lab-settings.md): it
# stops when it finds credentials, an ID token or boto3. The network is used for the package index only.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

found="$(env | grep -oE '^(AWS_[A-Z_]+|ACTIONS_ID_TOKEN_REQUEST_[A-Z]+)=' | tr -d '=' | sort | tr '\n' ' ' || true)"
if [ -n "$found" ]; then
  echo "data_qa_gate.sh: this job must not have access to AWS, but these variables are set: $found" >&2
  exit 1
fi

python="${PYTHON:-python}"
if [ "${1:-}" != "--no-install" ]; then
  "$python" -m venv --clear build/gate-venv
  python="build/gate-venv/bin/python"
  "$python" -m pip install --quiet --disable-pip-version-check --require-hashes --no-deps -r requirements-ci.txt
  "$python" -m pip check
fi
"$python" - <<'PY'
import importlib.util
import sys

if sys.version_info[:2] != (3, 12):
    sys.exit(f"data_qa_gate.sh: Python 3.12 is required, this is {sys.version.split()[0]}")
present = [name for name in ("boto3", "botocore") if importlib.util.find_spec(name)]
if present:
    sys.exit(f"data_qa_gate.sh: {', '.join(present)} is installed; the gate runs without the AWS SDK")
PY

"$python" -m evals.data_qa.gate

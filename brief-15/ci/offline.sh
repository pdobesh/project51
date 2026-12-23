#!/usr/bin/env bash
# The offline checks of Brief 15: the job `brief-15` of the shared ci.yml (brief-11/PLAN.md, 10.4).
#
#   bash ci/offline.sh                 install the pinned packages into build/ci-venv, then check
#   bash ci/offline.sh --no-install    check with the python on PATH (or in $PYTHON)
#
# Runs on ubuntu-24.04 with Python 3.12, from any directory. No AWS access and no secret: it is part of
# the required check, so it stops when it finds credentials, an ID token or boto3 (docs/lab-settings.md).
# The network is used for the package index only. Reads from other briefs:
# ../brief-12/ops/diagnose_rules.py (configuration A), ../brief-12/checks/limits.yaml, ../brief-12/handover/ and
# ../data-interfaces-v1.md (contracts/event-fields.json), ../brief-12/ops/migrations/0001_ops_tables.sql and
# ../brief-12/tools/migrate.py (the tests of the queries and of our own migration).
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

found="$(env | grep -oE '^(AWS_[A-Z_]+|ACTIONS_ID_TOKEN_REQUEST_[A-Z]+)=' | tr -d '=' | sort | tr '\n' ' ' || true)"
if [ -n "$found" ]; then
  echo "offline.sh: this job must not have access to AWS, but these variables are set: $found" >&2
  exit 1
fi

python="${PYTHON:-python}"
if [ "${1:-}" != "--no-install" ]; then
  "$python" -m venv --clear build/ci-venv
  python="build/ci-venv/bin/python"
  "$python" -m pip install --quiet --disable-pip-version-check --require-hashes --no-deps -r requirements-ci.txt
  "$python" -m pip check
fi
"$python" - <<'PY'
import importlib.util
import sys

if sys.version_info[:2] != (3, 12):
    sys.exit(f"offline.sh: Python 3.12 is required, this is {sys.version.split()[0]}")
present = [name for name in ("boto3", "botocore") if importlib.util.find_spec(name)]
if present:
    sys.exit(f"offline.sh: {', '.join(present)} is installed; the offline checks run without the AWS SDK")
PY

echo "== generated files"
"$python" -m triage_tools.schema --check
"$python" -m triage_tools.event_contract --check
"$python" -m triage_tools.build_fixture_tasks --check
"$python" -m triage_tools.build_column_injection_tasks --check
"$python" -m triage_evals.column_injection --check
"$python" -m triage_ops.blocked_examples --check
"$python" -m gateway.policies.render --check
"$python" -m bootstrap.render --check
"$python" -m triage_evals.scoreboard --check

echo "== leak check"
"$python" -m triage_tools.leak

echo "== tests"
"$python" -m pytest

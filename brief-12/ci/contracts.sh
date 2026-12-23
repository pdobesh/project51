#!/usr/bin/env bash
# The check of the data contracts in contracts/odcs/ (Brief 12, PLAN.md, SHOULD items): lint, and breaking changes on
# a pull request. The form is the one of brief-14/ci/contracts.sh.
#
#   BASE=<commit> bash ci/contracts.sh        install the pinned packages into build/contracts-venv, then lint the
#                                             contracts and compare them with their versions at the commit
#   bash ci/contracts.sh                      the same without the comparison
#   bash ci/contracts.sh --no-install         use the python on PATH (or in $PYTHON); BASE works here too
#
# Runs on ubuntu-24.04 with Python 3.12, from any directory. BASE is the base commit of the pull request, and the
# clone must have it (actions/checkout fetches only one commit unless fetch-depth says otherwise). On a
# pull_request event the script refuses to run without BASE, because it would then compare nothing and pass.
#
# An environment of its own: datacontract-cli brings boto3, which ci/offline.sh does not allow next to the tests. No
# AWS access and no secret all the same (docs/lab-settings.md): it stops when it finds credentials or an ID token. The
# network is used for the package index only. requirements-contracts.txt is compiled from datacontract-cli==1.3.1.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

# Names only: a value never reaches the log.
found="$(env | grep -oE '^(AWS_[A-Z_]+|ACTIONS_ID_TOKEN_REQUEST_[A-Z]+)=' | tr -d '=' | sort | tr '\n' ' ' || true)"
if [ -n "$found" ]; then
  echo "contracts.sh: this job must not have access to AWS, but these variables are set: $found" >&2
  exit 1
fi
if [ "${GITHUB_EVENT_NAME:-}" = "pull_request" ] && [ -z "${BASE:-}" ]; then
  echo "contracts.sh: BASE is empty on a pull request; set it to the base commit" >&2
  exit 1
fi

python="${PYTHON:-python}"
if [ "${1:-}" != "--no-install" ]; then
  if [ ! -f requirements-contracts.txt ]; then
    echo "contracts.sh: requirements-contracts.txt is missing; compile it with hashes from datacontract-cli==1.3.1" >&2
    exit 1
  fi
  "$python" -m venv --clear build/contracts-venv
  python="build/contracts-venv/bin/python"
  "$python" -m pip install --quiet --disable-pip-version-check --require-hashes --no-deps -r requirements-contracts.txt
  "$python" -m pip check
fi
"$python" - <<'PY'
import sys

if sys.version_info[:2] != (3, 12):
    sys.exit(f"contracts.sh: Python 3.12 is required, this is {sys.version.split()[0]}")
PY

"$python" -m contracts.check

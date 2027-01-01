#!/usr/bin/env bash
# The offline checks of Brief 12: the job `brief-12` of the shared ci.yml (brief-11/PLAN.md, 10.4).
#
#   bash ci/offline.sh                 install the pinned packages into build/ci-venv, then check
#   bash ci/offline.sh --no-install    check with the python on PATH (or in $PYTHON)
#
# Runs on ubuntu-24.04 with Python 3.12, from any directory. No AWS access and no secret: it is part of
# the required check, so it stops when it finds credentials, an ID token or boto3 (docs/lab-settings.md).
# The network is used for the package index only.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

# Names only: a value never reaches the log.
found="$(env | grep -oE '^(AWS_[A-Z_]+|ACTIONS_ID_TOKEN_REQUEST_[A-Z]+)=' | tr -d '=' | sort | tr '\n' ' ' || true)"
if [ -n "$found" ]; then
  echo "offline.sh: this job must not have access to AWS, but these variables are set: $found" >&2
  exit 1
fi

python="${PYTHON:-python}"
if [ "${1:-}" != "--no-install" ]; then
  "$python" -m venv --clear build/ci-venv
  python="build/ci-venv/bin/python"
  # One package of dbt-core exists only as a source archive. Pip would fetch its build requirement without a hash, so
  # the pinned `packaging` goes first and the build uses it (reference-data-stack.md, section 1.2).
  awk '/^packaging==/{p=1} p{print} p&&!/\\$/{exit}' requirements-ci.txt > build/build-backend.txt
  [ -s build/build-backend.txt ] || { echo "offline.sh: requirements-ci.txt does not pin packaging" >&2; exit 1; }
  pip=("$python" -m pip install --quiet --disable-pip-version-check --require-hashes --no-deps)
  "${pip[@]}" --only-binary=:all: -r build/build-backend.txt
  "${pip[@]}" --no-build-isolation --only-binary=:all: --no-binary=dbt-core-experimental-parser -r requirements-ci.txt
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

echo "== generated files are what their sources say"
"$python" tools/build_check_fixtures.py --check
"$python" tools/data_results_table.py --check --require-runs
"$python" tools/build_change_feed.py --check

# Two test files build throwaway dbt projects and take most of the time, so each runs beside the rest. So does the
# search for values to mask: the evidence is about 80 MB.
echo "== tests"
mkdir -p build
"$python" tools/redact.py --check results docs postmortems > build/redact-check.log 2>&1 &
masking=$!
"$python" -m pytest tests/test_dbt_handover.py > build/dbt-tests.log 2>&1 &
dbt=$!
"$python" -m pytest tests/test_change_feed.py > build/change-feed-tests.log 2>&1 &
feed=$!
status=0
"$python" -m pytest --ignore=tests/test_dbt_handover.py --ignore=tests/test_change_feed.py || status=1
wait "$dbt" || status=1
wait "$feed" || status=1
wait "$masking" || status=1
echo "== nothing to mask in the committed evidence"
cat build/redact-check.log
echo "== tests of the dbt handover"
cat build/dbt-tests.log
echo "== tests of the change feed"
cat build/change-feed-tests.log
exit "$status"

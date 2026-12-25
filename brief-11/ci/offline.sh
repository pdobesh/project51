#!/usr/bin/env bash
# The offline checks of Brief 11: the job `brief-11` of ci.yml.
#
#   bash ci/offline.sh                 install the pinned packages into build/ci-venv, then check
#   bash ci/offline.sh --no-install    check with the python on PATH (or in $PYTHON); its folder must also hold dbt
#
# The Terraform stacks have a job of their own (ci/stacks.sh). Runs on ubuntu-24.04 with Python 3.12, from any directory. No AWS access and no secret: it is part of
# the required check, so it stops when it finds credentials, an ID token or boto3 (docs/lab-settings.md). The network
# is used for PyPI and the GitHub release of one dbt package.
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
  python="$PWD/build/ci-venv/bin/python"
  bash ci/install_dbt.sh "$python" requirements-ci.txt
fi
# dbt and every script below use this Python.
PATH="$(dirname "$(command -v "$python")"):$PATH"
export PATH
python - <<'PY'
import importlib.util
import sys

if sys.version_info[:2] != (3, 12):
    sys.exit(f"offline.sh: Python 3.12 is required, this is {sys.version.split()[0]}")
present = [name for name in ("boto3", "botocore") if importlib.util.find_spec(name)]
if present:
    sys.exit(f"offline.sh: {', '.join(present)} is installed; the offline checks run without the AWS SDK")
PY

echo "== workflows"
python -m tools.check_workflows

echo "== tests"
# -rfEs: the log names every skipped test, for example the one that needs clones of the source repositories.
python -m pytest -rfEs

echo "== dbt on DuckDB, twice: the second build adds nothing to the incremental models"
rm -f build/dbt.duckdb
export DBT_PROFILES_DIR=. DBT_TARGET_PATH="$PWD/build/dbt-target" DBT_LOG_PATH="$PWD/build/dbt-logs"
# Offline there is no pipeline of Brief 12, also after its switch of stg_events_external.
(cd dbt && for run in 1 2; do dbt build --target duckdb --vars '{stg_events_external: false}' || exit 1; done)

echo "== the dbt docs site, one static page: build/dbt-docs/static_index.html"
# A target folder of its own keeps the manifest of the build; a relative one keeps its paths relative.
(cd dbt && DBT_TARGET_PATH=../build/dbt-docs dbt docs generate --static --target duckdb --vars '{stg_events_external: false}')
# The page is published, and dbt writes the absolute folder of the project into it.
sed -i "s#$PWD/#brief-11/#g" build/dbt-docs/static_index.html
if grep -qF "$HOME/" build/dbt-docs/static_index.html; then
  echo "offline.sh: the docs page holds a path below the home folder" >&2
  exit 1
fi

echo "== the SQL for Athena parses"
python -m tools.check_athena_sql

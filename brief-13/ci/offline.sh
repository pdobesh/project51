#!/usr/bin/env bash
# The offline checks of Brief 13: the job `brief-13` of the shared ci.yml (brief-11/PLAN.md, 10.4).
#
#   bash ci/offline.sh                 install the pinned packages into build/ci-venv, then check
#   bash ci/offline.sh --no-install    check with the python on PATH (or in $PYTHON)
#
# Runs on ubuntu-24.04 with Python 3.12, from any directory. No AWS access and no secret: it is part of
# the required check, so it stops when it finds credentials, an ID token or boto3 (docs/lab-settings.md).
# The network is used for the package index and for the public source repositories on GitHub, which are
# fetched at the commits pinned in kb/sources.yaml.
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

echo "== corpus and chunks, built twice: the same input gives the same bytes"
digest() { sha256sum build/kb/documents.ndjson build/kb/chunks.ndjson; }
"$python" -m kb.collect
"$python" -m kb.chunk
first="$(digest)"
"$python" -m kb.collect 2>/dev/null
"$python" -m kb.chunk
if [ "$first" != "$(digest)" ]; then
  echo "offline.sh: the second build differs from the first" >&2
  exit 1
fi
echo "$first"

echo "== random ranking and BM25 on the corpus just built"
# A document on a `removed` list is gone on purpose; the queries that need it are left out. Not compared with
# kb/results/: that is the record of one measurement, and the corpus may have changed since.
excluded="$("$python" - <<'PY'
from kb import collect, contract

for source in collect.parse_sources(contract.SOURCES.read_text(encoding="utf-8")):
    for path in source.removed:
        print(f"--exclude-doc={source.name}/{path}")
PY
)"
# shellcheck disable=SC2086  # one option per line, and a document ID holds no space
"$python" -m kb.evaluate $excluded

echo "== role policies: the golden files are the render"
"$python" -m bootstrap.render --check

echo "== the zip of the search function"
"$python" tools/package_lambda.py

echo "== replay: the recorded ranking of every release, computed again with NumPy"
"$python" -m kb.replay

echo "== results: the tables of README.md are what the committed evidence gives"
"$python" -m tools.results --check

echo "== tests (redaction with canaries, chunker, metrics, golden set, build, experiment, release, drills, tools, policies)"
"$python" -m pytest

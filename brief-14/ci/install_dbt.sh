#!/usr/bin/env bash
# Install the packages of a requirements file that holds dbt-core 1.12 (reference-data-stack.md, section 1.2).
#
#   bash ci/install_dbt.sh <python> <requirements file>
#
# The same steps as brief-11/ci/install_dbt.sh, kept here so that the scripts of this brief need only its folder.
#
# One package of dbt-core exists only as a source archive. Pip would fetch its build requirement without a hash, so the
# pinned `packaging` goes first and the build uses it. The network is used for PyPI and for GitHub, where the archive
# fetches its wheel and compares the SHA-256.
set -euo pipefail

python="$1"
requirements="$2"
backend="$(mktemp)"
trap 'rm -f "$backend"' EXIT
awk '/^packaging==/{p=1} p{print} p&&!/\\$/{exit}' "$requirements" > "$backend"
[ -s "$backend" ] || { echo "install_dbt.sh: $requirements does not pin packaging" >&2; exit 1; }
pip=("$python" -m pip install --quiet --disable-pip-version-check --require-hashes --no-deps)
"${pip[@]}" --only-binary=:all: -r "$backend"
"${pip[@]}" --no-build-isolation --only-binary=:all: --no-binary=dbt-core-experimental-parser -r "$requirements"
"$python" -m pip check

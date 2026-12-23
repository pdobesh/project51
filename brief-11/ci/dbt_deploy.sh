#!/usr/bin/env bash
# The steps of dbt-deploy.yml, in this order (role rl-data-ci-dbt). Run them only there.
#
#   migrate    the tables of rl_ops that dbt does not build (Briefs 12 and 15)
#   close      the metric tool of Brief 14 stops answering: dbt replaces its tables one after the other
#   build      every model but ops_releases, with the tests
#   record     one row in rl_ops.ops_releases, only after a good build; its times are those of the build
#   open       the metric tool answers again, with the same release ID
#   manifest   for the slim builds of pull requests
#
# RELEASE_ID comes from the workflow, which makes it once. After a failed build the later steps do not run: the metric
# tool stays closed until the next good build, on purpose (brief-14/tools/serve_release.py).
# The output holds bucket names: pipe it through tools/mask.py.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
source ci/dbt_env.sh rl-data-etl etl
[[ "${RELEASE_ID:-}" =~ ^[0-9]+-[0-9]+$ ]] || { echo "dbt_deploy.sh: RELEASE_ID is <run ID>-<attempt>" >&2; exit 1; }

# NOT_DEPLOYED comes from the workflow too: the briefs whose stack does not exist yet. Brief 14 serves tables of
# Brief 12, so 12 is never missing alone. A brief taken off the list too early stops the job with an error.
case "${NOT_DEPLOYED-unset}" in
  "" | 14 | "12 14") ;;
  *) echo "dbt_deploy.sh: NOT_DEPLOYED is empty, '14' or '12 14'" >&2; exit 1 ;;
esac
missing() { [[ " $NOT_DEPLOYED " == *" $1 "* ]]; }

migrate() {
  if missing 12; then echo "Brief 12 is not deployed: no migrations"; return; fi
  # One series of numbers for the repository: 0002_ops_actions.sql of Brief 15 is the log of the approved actions.
  local folders=(--dir ../brief-12/ops/migrations --dir ../brief-15/ops/migrations)
  python ../brief-12/tools/migrate.py --lake-bucket "$RL_LAKE_BUCKET" --workgroup rl-data-etl \
    --output "s3://$RL_RESULTS_BUCKET/etl/" "${folders[@]}"
}

close() { missing 14 || (cd ../brief-14 && python -m tools.serve_release begin); }

open() { missing 14 || (cd ../brief-14 && python -m tools.serve_release finish --release-id "$RELEASE_ID"); }

# With milliseconds: the model ops_releases refuses any other form.
now() { date -u +%Y-%m-%dT%H:%M:%S.%3NZ; }

build() {
  local started exclude=(tag:release)
  if missing 12; then exclude+=(source:rl_ops+); fi
  if missing 14; then exclude+=(path:models/serve); fi
  rm -rf build/release
  mkdir -p build/release
  started="$(now)"
  run_dbt build --exclude-resource-type unit_test --exclude "${exclude[@]}"
  # `record` runs dbt again and overwrites both files.
  cp build/dbt-target/manifest.json build/dbt-target/run_results.json build/release/
  echo "$started $(now)" > build/release/times
}

record() {
  local started finished invocation
  read -r started finished < build/release/times
  invocation="$(python -c 'import json; print(json.load(open("build/release/run_results.json"))["metadata"]["invocation_id"])')"
  run_dbt build --select ops_releases --vars "{release_id: '$RELEASE_ID', release_invocation_id: '$invocation', release_commit: '$GITHUB_SHA', release_started_at: '$started', release_finished_at: '$finished'}"
}

manifest() {
  aws s3 cp build/release/manifest.json "s3://$RL_LAKE_BUCKET/ops/manifests/main/manifest.json" --only-show-errors
  echo "stored the manifest of release $RELEASE_ID"
}

case "${1:-}" in
  migrate | close | build | record | open | manifest) "$1" ;;
  *) echo "dbt_deploy.sh: give migrate, close, build, record, open or manifest" >&2; exit 1 ;;
esac

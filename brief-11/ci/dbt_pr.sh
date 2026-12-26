#!/usr/bin/env bash
# The dbt build of a pull request, and its removal (dbt-pr.yml, role rl-data-ci-pr).
#
#   bash ci/dbt_pr.sh build <number>      into the database rl_pr_<number> and below pr/<number>/ of the lake bucket
#   bash ci/dbt_pr.sh cleanup <number>    delete both, and prove that they are gone
#
# With the manifest of main: the changed models and everything below them; the other models are read from main.
# Without it (before the first dbt-deploy): every model, from the committed fixtures.
# The output holds bucket names: pipe it through tools/mask.py.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

command="${1:-}"
number="${2:-}"
[[ "$number" =~ ^[1-9][0-9]{0,8}$ ]] || { echo "dbt_pr.sh: '$number' is not a pull request number" >&2; exit 1; }
source ci/dbt_env.sh rl-data-ci ci
database="rl_pr_$number"
prefix="pr/$number/"
error="$(mktemp)"
trap 'rm -f "$error"' EXIT

fixtures_as_raw_events() {
  aws s3 sync fixtures/raw/ "s3://$RL_LAKE_BUCKET/${prefix}raw/" --delete --only-show-errors
  aws glue create-database --database-input "Name=$database" 2> "$error" || only_error AlreadyExistsException "$error"
  # The table of main with another location, so that its columns are written in one place only (infra/11-lake).
  aws glue get-table --database-name rl_raw --name events --output json |
    python -c '
import json, sys
table = json.load(sys.stdin)["Table"]
new = {key: table[key] for key in ("Name", "TableType", "Parameters", "PartitionKeys", "StorageDescriptor")}
new["StorageDescriptor"]["Location"] = sys.argv[1]
print(json.dumps(new))' "s3://$RL_LAKE_BUCKET/${prefix}raw/" > build/pr-raw-table.json
  aws glue delete-table --database-name "$database" --name events 2> "$error" || only_error EntityNotFoundException "$error"
  aws glue create-table --database-name "$database" --table-input file://build/pr-raw-table.json
}

build() {
  mkdir -p build/dbt-state
  rm -f build/dbt-state/manifest.json build/dbt-target/run_results.json
  if aws s3api get-object --bucket "$RL_LAKE_BUCKET" --key ops/manifests/main/manifest.json \
    build/dbt-state/manifest.json > /dev/null 2> "$error"; then
    echo "mode=slim" >> "$GITHUB_OUTPUT"
    # Two exclusions of dbt/README.md: the table of the large volume would pass the limit of the workgroup, and the
    # release record has no values here. The raw events stay those of main, or every model would count as changed.
    # --favor-state: a table that an earlier push left in the database of the pull request is not used.
    local skip=(tag:volume tag:release)
    # While Brief 12 is not deployed, what reads its tables cannot be built; --defer does not help for a source.
    if ! aws glue get-table --database-name rl_ops --name ops_batches > /dev/null 2> "$error"; then
      only_error EntityNotFoundException "$error"
      skip+=(source:rl_ops+)
    fi
    run_dbt build --exclude-resource-type unit_test --vars "{scratch_schema: $database}" \
      --select state:modified+ --exclude "${skip[@]}" --defer --favor-state --state "$PWD/build/dbt-state"
  else
    only_error NoSuchKey "$error" # a missing right is another error, never "no manifest"
    echo "mode=full" >> "$GITHUB_OUTPUT"
    fixtures_as_raw_events
    # The pipeline tables of Brief 12 are not part of the fixtures on Athena, so what reads them is left out, and the
    # serving models too (dbt/README.md).
    run_dbt build --exclude-resource-type unit_test --exclude source:rl_ops+ path:models/serve tag:release \
      --vars "{scratch_schema: $database, raw_schema: $database, raw_table: events, stg_events_external: false}"
  fi
}

cleanup() {
  local left name
  # The second one is of tools/parity.py, which removes it itself unless the run was killed. Its objects are below
  # the same prefix.
  for name in "$database" "${database}_parity"; do
    aws glue delete-database --name "$name" 2> "$error" || only_error EntityNotFoundException "$error"
  done
  aws s3 rm "s3://$RL_LAKE_BUCKET/$prefix" --recursive --only-show-errors
  for name in "$database" "${database}_parity"; do
    if aws glue get-database --name "$name" > /dev/null 2> "$error"; then
      echo "dbt_pr.sh: the database $name is still there" >&2
      exit 1
    fi
    only_error EntityNotFoundException "$error"
  done
  left="$(aws s3api list-objects-v2 --bucket "$RL_LAKE_BUCKET" --prefix "$prefix" --max-items 1 --query "length(Contents || \`[]\`)" --output text)"
  [ "$(head -n 1 <<< "$left")" = 0 ] || { echo "dbt_pr.sh: there are still objects below $prefix" >&2; exit 1; }
  echo "$database and $prefix are gone"
}

case "$command" in
  build | cleanup) "$command" ;;
  *) echo "dbt_pr.sh: give build or cleanup" >&2; exit 1 ;;
esac

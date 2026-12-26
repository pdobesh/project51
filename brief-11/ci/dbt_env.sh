# shellcheck shell=bash
# Read with `source` by dbt_pr.sh and dbt_deploy.sh: what dbt/profiles.yml takes from the environment.
# $1: the Athena workgroup, $2: its prefix in the results bucket.
account="${MASK_ACCOUNT_ID:?tools/oidc_env.sh sets it}"
export RL_LAKE_BUCKET="rl-data-lake-$account-eu-north-1"
export RL_RESULTS_BUCKET="rl-data-athena-results-$account-eu-north-1"
export RL_ATHENA_WORKGROUP="$1" RL_RESULTS_PREFIX="$2"
export DBT_PROFILES_DIR=. DBT_TARGET_PATH="$PWD/build/dbt-target" DBT_LOG_PATH="$PWD/build/dbt-logs"

run_dbt() { # the unit tests are written for DuckDB and run in ci.yml
  local command="$1"
  shift
  (cd dbt && dbt "$command" --target athena "$@")
}

# The error of an AWS call that failed, when it is this one. Anything else stops the script.
only_error() { # $1: the code, $2: the file with the message
  if ! grep -qE "\(($1)\)" "$2"; then
    cat "$2" >&2
    exit 1
  fi
}

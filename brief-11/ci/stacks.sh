#!/usr/bin/env bash
# The Terraform stacks of all briefs: one table for ci.yml and terraform.yml.
#
#   bash ci/stacks.sh check [stack ...]   prepare, fmt, init without a backend, validate, test; without AWS access.
#                                         No name: every stack that exists, and an error for one the table misses
#   bash ci/stacks.sh deployed            the existing stacks that terraform.yml deploys, as a JSON list
#   bash ci/stacks.sh prepare <stack>     build the function packages; before the role is assumed
#   bash ci/stacks.sh init|plan|apply <stack>   the steps of terraform.yml, never by hand (the owner has tools/apply.py)
#
# init, plan and apply write to $RUNNER_TEMP/tf.log, because the output holds the account ID. The workflow shows the
# file through tools/mask.py.
set -euo pipefail

root="${STACKS_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)}"

# In the order of deployment (reference-data-stack.md, 4.6): name, folder, who deploys it.
#
# 15-triage: reads the IDs of the gateway and the policy engine from two SSM parameters under /rl/data/gateway/. Its plan
#   fails until 14-serve, which writes them, is deployed.
# 14-governance: an exercise the owner builds and removes in one session (its README.md). Checked, never deployed here.
# 15-action: optional, so it comes last: if it fails, no other stack waits for it. It needs only 12-ingest.
readonly TABLE="
bootstrap      brief-11/bootstrap             owner
11-lake        brief-11/infra/11-lake         pipeline
12-ingest      brief-12/infra/12-ingest       pipeline
13-kb          brief-13/infra/13-kb           pipeline
14-serve       brief-14/infra/14-serve        pipeline
14-governance  brief-14/infra/14-governance   owner
15-triage      brief-15/infra/15-triage       pipeline
15-action      brief-15/infra/15-action       pipeline
"

fail() {
  echo "stacks.sh: $*" >&2
  exit 1
}

# Without AWS access. The same bytes every time: the plan job and the apply job each build the packages.
prepare() {
  if env | grep -qE '^AWS_'; then fail "the packages are built before the role is assumed, but AWS_* variables are set"; fi
  local python="${PYTHON:-python}"
  case "$1" in
    12-ingest) (cd "$root/brief-12" && "$python" tools/package_lambda.py --contracts ../brief-11/contracts) ;;
    13-kb) (cd "$root/brief-13" && "$python" tools/package_lambda.py) ;;
    14-serve)
      # The packaging of Brief 14 checks its semantic layer first, which needs packages that a runner does not have.
      if ! "$python" -c 'import jsonschema, sqlglot, yaml' 2> /dev/null; then
        local venv
        venv="$(mktemp -d)"
        "$python" -m venv "$venv"
        python="$venv/bin/python"
        # Wheels only: the job that runs this may ask for an ID token, so no build code of a package may run here. The
        # one pin that exists only as a source archive belongs to dbt, which the packaging does not run: it is left out.
        awk '/^dbt-core-experimental-parser==/ { skip = 1 } !skip { print } skip && !/\\\r?$/ { skip = 0 }' \
          "$root/brief-14/requirements-ci.txt" > "$venv/wheels-only.txt"
        "$python" -m pip install --quiet --disable-pip-version-check --require-hashes --no-deps --only-binary=:all: \
          -r "$venv/wheels-only.txt"
      fi
      (cd "$root/brief-14" && "$python" -m tools.package_lambda metric boundary sql --download) ;;
    15-triage) (cd "$root/brief-15" && "$python" -m gateway.package_lambda evidence) ;;
  esac
}

folder_of() {
  local folder
  folder="$(awk -v name="$1" '$1 == name { print $2 }' <<< "$TABLE")"
  [ -n "$folder" ] || fail "unknown stack '$1'"
  echo "$folder"
}

exists() { compgen -G "$root/$1/*.tf" > /dev/null; }

existing() { # $1: a deployer, or nothing for all
  local name folder deployer
  while read -r name folder deployer; do
    if [ -n "$name" ] && [ "${1:-$deployer}" = "$deployer" ] && exists "$folder"; then echo "$name"; fi
  done <<< "$TABLE"
}

# A root module is a folder with a backend. One that nobody listed would never be checked.
no_stack_is_missing() {
  local file folder
  for file in "$root"/brief-*/infra/*/*.tf "$root"/brief-*/bootstrap/*.tf; do
    if [ -f "$file" ] && grep -qE '^[[:space:]]*backend[[:space:]]+"' "$file"; then
      folder="$(dirname "${file#"$root/"}")"
      awk -v folder="$folder" '$2 == folder { found = 1 } END { exit !found }' <<< "$TABLE" ||
        fail "$folder is a stack, but not in the table of brief-11/ci/stacks.sh"
    fi
  done
}

check_one() {
  local folder log
  folder="$root/$(folder_of "$1")"
  exists "$(folder_of "$1")" || fail "the stack $1 does not exist"
  echo "== $1"
  prepare "$1"
  # terraform test ends well without a single test.
  compgen -G "$folder/tests/*.tftest.hcl" > /dev/null || fail "$1 has no tests"
  terraform -chdir="$folder" init -backend=false -input=false -lockfile=readonly -no-color > /dev/null
  terraform -chdir="$folder" validate -no-color
  log="$(mktemp)"
  terraform -chdir="$folder" test -no-color | tee "$log"
  grep -qE '^Success! [1-9][0-9]* passed, 0 failed' "$log" || fail "$1: no test passed, or not all of them ran"
  rm -f "$log"
}

check() {
  local name infra
  local -a names=("$@")
  if env | grep -qE '^(AWS_|ACTIONS_ID_TOKEN_REQUEST_)'; then fail "the checks must not have access to AWS"; fi
  if [ "${#names[@]}" -eq 0 ]; then
    no_stack_is_missing
    mapfile -t names < <(existing)
    # The whole folders, so that the shared modules are formatted too.
    for infra in "$root"/brief-*/infra "$root"/brief-11/bootstrap; do
      if [ -d "$infra" ]; then terraform fmt -check -recursive -diff "$infra"; fi
    done
  else
    for name in "${names[@]}"; do terraform fmt -check -recursive -diff "$root/$(folder_of "$name")"; done
  fi
  [ "${#names[@]}" -gt 0 ] || fail "there is no stack to check"
  for name in "${names[@]}"; do check_one "$name"; done
}

output() { printf '%s\n' "$1" >> "$GITHUB_OUTPUT"; }

init() {
  local folder brief
  folder="$(folder_of "$1")"
  brief="${folder%%/*}"
  terraform -chdir="$root/$folder" init -input=false -no-color -lockfile=readonly \
    -backend-config="bucket=tfstate-${MASK_ACCOUNT_ID:?tools/oidc_env.sh sets it}-eu-north-1" \
    -backend-config="key=project51/$brief/$1/terraform.tfstate" \
    -backend-config="region=eu-north-1" -backend-config="encrypt=true" -backend-config="use_lockfile=true" \
    >> "$RUNNER_TEMP/tf.log" 2>&1 || fail "the init of $1 failed; a later step shows the masked output"
}

# -lock=false: a plan writes no state, and the plan role has no right to write the lock. If the state changes before
# the apply, Terraform refuses the saved plan as stale.
plan() {
  local code=0
  terraform -chdir="$root/$(folder_of "$1")" plan -input=false -no-color -lock=false -detailed-exitcode \
    -out="$RUNNER_TEMP/tfplan" >> "$RUNNER_TEMP/tf.log" 2>&1 || code=$?
  case "$code" in
    0) output "changes=false" ;;
    2) output "changes=true" ;;
    *) fail "the plan of $1 failed; a later step shows the masked output" ;;
  esac
}

# The saved plan and nothing else.
apply() {
  terraform -chdir="$root/$(folder_of "$1")" apply -input=false -no-color "$RUNNER_TEMP/tfplan" \
    >> "$RUNNER_TEMP/tf.log" 2>&1 || fail "the apply of $1 failed; a later step shows the masked output"
}

command="${1:-}"
shift || true
case "$command" in
  check) check "$@" ;;
  deployed) existing pipeline | python3 -c 'import json, sys; print(json.dumps(sys.stdin.read().split()))' ;;
  prepare | init | plan | apply)
    [ "$#" -eq 1 ] || fail "$command needs one stack"
    folder_of "$1" > /dev/null
    if [ "$command" != prepare ]; then
      existing pipeline | grep -Fx -- "$1" > /dev/null || fail "terraform.yml does not deploy $1"
    fi
    "$command" "$1"
    ;;
  *) fail "give check, deployed, prepare, init, plan or apply" ;;
esac

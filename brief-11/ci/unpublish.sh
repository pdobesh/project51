#!/usr/bin/env bash
# Remove one published batch: start the state machine rl-data-unpublish of Brief 12 and wait for its end
# (brief-11/PLAN.md, 10.5; brief-12/PLAN.md, D17). It deletes under the lock of the pipeline. Run by dbt-deploy.yml.
#
#   BATCH_ID=<16 hex characters> REASON=<one line> bash ci/unpublish.sh [check]
#
# `check` only looks at the two values; it runs before the role is assumed. Prints the status, the error and the
# masked cause, never the input or the output of the execution.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

fail() {
  echo "unpublish.sh: $*" >&2
  exit 1
}

[[ "${BATCH_ID:-}" =~ ^[0-9a-f]{16}$ ]] || fail "batch_id is 16 lower-case hex characters"
[[ "${REASON:-}" =~ [^[:space:]] && "$REASON" != *[[:cntrl:]]* && "${#REASON}" -le 200 ]] || fail "reason is one line of 1 to 200 characters"
if [ "${1:-}" = check ]; then exit 0; fi

mask="${MASK_TOOL:-../tools/mask.py}"
machine="rl-data-unpublish"
name="gha-$GITHUB_RUN_ID-$GITHUB_RUN_ATTEMPT"
arn="arn:aws:states:eu-north-1:${MASK_ACCOUNT_ID:?tools/oidc_env.sh sets it}"
answer="$(mktemp)"
trap 'rm -f "$answer"' EXIT

call() { # a message of the AWS CLI holds ARNs
  if ! aws stepfunctions "$@" --output json > "$answer" 2>&1; then
    python "$mask" "$answer" >&2
    fail "the call $1 failed"
  fi
}

input="$(python -c 'import json, os; print(json.dumps({"batch_id": os.environ["BATCH_ID"], "reason": os.environ["REASON"]}))')"
call start-execution --state-machine-arn "$arn:stateMachine:$machine" --name "$name" --input "$input"
echo "started $machine, execution $name"

# The machine waits up to 15 minutes for the lock and then runs a few queries.
deadline=$((SECONDS + ${WAIT_SECONDS:-1800}))
while :; do
  call describe-execution --execution-arn "$arn:execution:$machine:$name" --included-data METADATA_ONLY
  status="$(python -c 'import json, sys; print(json.load(open(sys.argv[1]))["status"])' "$answer")"
  if [ "$status" != RUNNING ]; then break; fi
  if [ "$SECONDS" -ge "$deadline" ]; then
    fail "the execution $name still runs and nothing stops it. When it has succeeded, start this workflow with the action build"
  fi
  sleep "${POLL_SECONDS:-10}"
done

python -c '
import json, sys
execution = json.load(open(sys.argv[1]))
for key in ("status", "error", "cause"):
    if execution.get(key):
        print(key + ": " + " ".join(str(execution[key]).split()))' "$answer" | python "$mask"
[ "$status" = SUCCEEDED ] || fail "the batch was not removed; the marts are not rebuilt"

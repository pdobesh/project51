# Brief 15: data incident triage under the release gate

An agent reads the evidence about one batch of data and proposes a diagnosis and one action. It changes nothing:
code outside the model checks every proposal, and a person decides. The question is whether it beats plain rules,
and the answer is a table over 43 recorded tasks.

The assignment is in [BRIEF.md](BRIEF.md), the plan and its state in [PLAN.md](PLAN.md) (Czech), the contract
between the parts in [docs/interfaces.md](docs/interfaces.md).

**State, 2026-12-23: the offline part exists and is tested. Nothing is deployed, no task is recorded and no model
has been called.** So there is no result.

## Scoreboard

<!-- scoreboard:start (written by python -m triage_evals.scoreboard --write; do not edit) -->
There is no result yet: configurations A, B and D have not all run over the whole recorded task set.
<!-- scoreboard:end -->

## What exists

| Part | Where | Tested by |
|---|---|---|
| Proposal schema and output policy: the proposal passes unchanged, or a fixed escalation takes its place | `contracts/`, `triage_ops/` | an allowed and a blocked case per rule; three [hand-made blocked examples](triage_ops/examples/README.md) |
| Five read-only evidence tools, pure functions over one snapshot | `triage_tools/service.py`, `schema.py` | wrong arguments, wrong types, text from the data only as `untrusted_data` |
| Recorder: from the rows of a drill run to a task folder | `triage_tools/record_task.py` | it writes nothing when a row is missing, of another type, or names the class |
| Leak check: nothing on the model's side names a fault class | `triage_tools/leak.py` | every tool result for every argument the tools can tell apart |
| Agent loop with recording and replay | `triage_agent/` | a scripted model: budgets, unknown tools, no proposal, changed prompt |
| Configuration A (the rules of Brief 12), graders, counting, scoreboard | `triage_evals/` | tasks made in memory |
| Live runner: records three trials per task, continues after an interruption | `triage_evals/live.py` | a scripted model; what it records replays without a difference |
| Release gate `evals-data` | `triage_evals/gate.py`, `handover/` | every rule failing once |
| Cedar policies of the target `evidence` | `gateway/policies/` | golden files; decision matrix in cedarpy |
| Role of the evidence function, one statement for the gateway role | `bootstrap/` | golden files; no S3 write, no `"*"`; `rl-data-agent` gets nothing |

## What is made up or provisional

- **The tasks in `fixtures/tasks/`** are written by hand for the tests. They never count: the scoreboard accepts
  only a full set of 43 from `evals/data_incident/tasks/`.
- **The SQL in `triage_tools/readers.py`** is a draft. No engine has parsed it, and the live reader is not built.
- **Two event type names in the fixtures**, `drill.completed` and `eval.result`, are placeholders that Brief 12 still
  uses. The approved names are `drill_run` and `eval_result`.

## What does not exist yet

The stack `infra/15-triage` and the Lambda, the live reader for the recorder, the 43 tasks with the owner's two rounds of labels,
the recordings, the reference of the gate, "Where it was wrong", ADR 0005, and the whole SHOULD part. All of it
waits for the deployment of Briefs 11, 12 and 14. The calls for the shared probe are in `probe.yaml`.

## Run the tests

No AWS account is needed, and the script stops if it finds AWS credentials. Python 3.12:

```bash
bash ci/offline.sh                # what CI runs: installs the pinned packages into build/ci-venv, then checks
bash ci/offline.sh --no-install   # the same checks with the python on PATH
```

After a change of a source, rewrite the generated files:

```bash
python -m triage_tools.schema --write
python -m triage_tools.build_fixture_tasks --write
python -m triage_ops.blocked_examples --write
python -m gateway.policies.render --write
python -m bootstrap.render --write
python -m triage_evals.scoreboard --write
```

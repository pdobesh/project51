# Data interfaces v1

**Status: approved by the owner on 2026-12-23 and in force**, with the recommendations of section 10.
The decisions **I1** to **I21** are listed in section 10; a mark such as **[I1]** in the text points there.

This document fixes the event envelope, the fields of every event type, the hash inputs, the object
layout and the definitions the marts use. The JSON Schemas in `brief-11/contracts/`, the collectors,
the dbt models and Briefs 12 to 15 are built from it.

Out of scope: tables in `rl_ops`. The release record `rl_ops.ops_releases` is a dbt model of Brief 11;
every other table in `rl_ops` comes from a migration, run by Brief 12's `tools/migrate.py`
(`rl_ops.ops_actions` from the folder of Brief 15).

Source citations have the form `project43: tools/drill.py:597` and are valid at these commits, the
heads of the `main` branches on GitHub on 2026-12-23. They are not yet the pins of
`brief-11/collectors/sources.yaml`; the owner sets those. `project43` has moved on by three commits since
(`04c02a6`); its results and drill limits are unchanged.

| Repository | Commit | What is read |
|---|---|---|
| `pdobesh/project43` (Brief 3) | `e38527147aa252bf2e23ff77c53b0c9bd0ff3d39` | 12 drill results |
| `pdobesh/project44` (Brief 4) | `7166c7a3e31e195a8784e40b87aba27f34d0308f` | 7 drill results |
| `pdobesh/project45` (Brief 5) | `52795ded204d1c1bb8aeec3abb54106c61156360` | 90 agent runs (135 recorded model calls) |
| `pdobesh/project46` (Brief 6) | `0e995df78d8e4ab6181e258ac7de442c4bd9fd51` | 1 agent run through the gateway |
| `pdobesh/project50` (Brief 10) | `37c8ed54bdf00daa29014959b408d231b9b365f8` | evaluation format; no live result yet |

## 1. General rules

1. **Only committed files at the pinned commit are read**, through `git`, never from a working tree.
   `results/evidence/` is never read.
2. **No free text in a payload** (one exception, `synthetic_note`, see **[I18]**). Allowed: numbers, booleans, timestamps, hashes, and names or statuses
   from a closed list or a fixed pattern. Not allowed: prompts, model answers, summaries, notes, log
   lines, tool arguments, error messages, URLs. Each event type lists what it drops.
3. **No collection time, host name, user name or tool version** anywhere in an event. Two runs of a
   collector on the same commits give identical bytes.
4. **Every key is always present.** A value the source does not have is `null`, never a missing key.
   Schemas have `additionalProperties: false` at every level.
5. **All keys are lowercase `snake_case`**, `^[a-z][a-z0-9_]*$`, also inside `payload`. The JSON SerDe
   of Athena lowercases keys by default (`case.insensitive`), so a mixed-case key would differ between
   DuckDB and Athena. For the same reason data never becomes a key: alerts are a list of objects with
   `alert_name`, not an object keyed by the alert name as in the source.
6. **A collector stops with an error** on an unknown value of a closed list, a missing natural key, a
   missing `occurred_at` or a duplicate `event_id` in one batch. It never guesses and never skips.
7. **The same `event_id` always has the same `occurred_at`.** Both merges (Brief 11's and Brief 12's)
   may prune by day, so an event that moved to another day would be inserted twice.

### Number and time formats

| Kind | JSON type | Format |
|---|---|---|
| Time | string | UTC, exactly `YYYY-MM-DDTHH:MM:SS.mmmZ`. A source with whole seconds gets `.000` |
| Measured seconds (`*_seconds`) | number | a Python `float` rounded to 1 decimal, so always written with a decimal point: `85.3`, `890.0` |
| Configured seconds (`*_limit_seconds`, `observation_window_seconds`) | integer | as in the source |
| Milliseconds, tokens, counts | integer | |
| Money (`cost_usd`) | **string** | decimal USD without exponent and without trailing zeros, `^[0-9]+(\.[0-9]+)?$`, as `project50: evals/suite.py:140` writes it: `0`, `0.000463905` |
| Hash | string | lowercase hex |

Money is text because costs are far below one cent: Python writes such a float as `2e-05`, and the
scoreboard of Brief 10 is computed with `Decimal`. Staging casts it to a decimal type. `NaN` and
`Infinity` are forbidden (`allow_nan=False`).

## 2. The envelope, `envelope-v1`

Twelve fields, all required, none nullable.

| Field | Type and format | Meaning |
|---|---|---|
| `event_id` | string, `^[0-9a-f]{64}$` | Identity of the source record (section 3.1). The merge key |
| `event_type` | string: `drill_run`, `eval_result`, `agent_run`, `tool_call`; for Brief 12 also `data_drill_run`, `synthetic_note` **[I18]** | Selects the payload schema **[I9]** |
| `schema_version` | integer, `1` | Version of the event type's schema. That schema names the envelope version it uses, so one number is enough |
| `source` | string, `^[a-z][a-z0-9_]{0,63}$` | Name of the source, equal to `source=` in the object key |
| `occurred_at` | string, time | When the thing happened, never when it was collected. Defined per event type |
| `source_repo` | string, `<owner>/<name>` | GitHub repository of the source record |
| `source_commit` | string, `^[0-9a-f]{40}$` | Pinned commit the record was read from |
| `source_path` | string | Path in that repository, `/` as separator, no leading `/`. A directory when one event joins several files of it |
| `batch_id` | string, `^[0-9a-f]{16}$` | The batch, equal to `batch=` in the object key (section 3.2) |
| `content_sha256` | string, `^[0-9a-f]{64}$` | Hash of the content (section 3.3) |
| `synthetic` | boolean | `true` when a generator made the event, `false` when it records a real run **[I15]** |
| `payload` | object | Fields of the event type (sections 4 to 6) |

### Sources

| `source` | Reads | Event types | Events today | Session |
|---|---|---|---|---|
| `drills_b03` | `project43` `results/*.json` | `drill_run` | 12 | A |
| `drills_b04` | `project44` `results/*.json` | `drill_run` | 7 | A |
| `evals_b10` | `project50` `evals/results/*/*-live.json` | `eval_result` | 0 | A |
| `agent_b05` | `project45` `triage-agent/recordings/`, `results/agent/` | `agent_run`, `tool_call` | 90 and 301 | B |
| `agent_b06` | `project46` `results/gateway/agent-*.json` | `agent_run`, `tool_call` | 1 and 3 | B |
| `agent_b10` | `project50` `evals/recordings/` with its live results | `agent_run`, `tool_call` | 0 | B |

There is no `agent_b07`, `agent_b08` or `agent_b09`: those repositories hold only copies of the Brief 5
and Brief 6 files, or no agent run at all **[I1]**. While `evals_b10` has no real file, Session A feeds
it a small result file in the same format with `synthetic = true`.

## 3. Hash inputs

All three hashes are SHA-256 over UTF-8 bytes of **canonical JSON**, the function Brief 12 already has
in `brief-12/ops/events.py:21`:

```python
json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
```

Inputs with several parts are joined as a JSON array, in the order given. An array needs no separator
rule: `["a","bc"]` and `["ab","c"]` can never give the same bytes. No newline is added.

### 3.1 `event_id`

SHA-256 of `[event_type, source_repo, key part 1, key part 2, …]`, 64 hex characters. The natural key of
each event type is fixed in sections 4 to 6; strings stay JSON strings, integers JSON integers, booleans
JSON booleans. The commit and the path are not in it, so a moved pin keeps the ID.

### 3.2 `batch_id`

The first 16 hex characters of SHA-256 of `[source, dt, source_commit, revision]`. `dt` is the UTC day of
`occurred_at`, `YYYY-MM-DD`. `revision` is an integer per source in `brief-11/collectors/sources.yaml`, starting
at 1. One object is one batch: all events of one source, one day, one commit and one revision.

This derivation is for collectors. Brief 12's drill generator draws batch IDs from a seed, so that an ID
says nothing about the fault. A consumer may rely on the format only, never on the derivation.

**When to raise `revision` [I10]:** when a collector or schema is corrected and the commit stays the same.
Without it the key exists already, `load_raw.py` skips it and the correction never arrives. It helps for
records that were missing. A record that is already loaded and changes keeps its `event_id`, so rule
**[I3]** still stops it: that is a rebuild of the table, decided by the owner. The old object stays under
`incoming/`, so such a rebuild also needs a list of replaced batches to leave out. Phase A4 designs it.

### 3.3 `content_sha256`

SHA-256 of the canonical JSON of the whole event **without** `content_sha256`, `batch_id`,
`source_commit` and `source_path`. The same record in a new batch or after a moved pin keeps its hash.
It is computed in Python from the event, never in SQL: an engine may write `174.0` or the key order
differently.

### 3.4 Worked example

Computed with Python 3.12 from the real file `results/2026-12-16-oom-kill-1.json` of `project43` at the
commit above. `content_sha256` was also computed with Brief 12's `events.content_sha256()`, with the
same result, and it stayed the same after `source_commit` and `batch_id` were changed.

`event_id`:

```
input   ["drill_run","pdobesh/project43","2026-12-16-oom-kill-1"]
sha256  49d4e9fc2753172ea04a378f077fed65729d7d8517f3d4780af278da2c375869
```

`batch_id`:

```
input   ["drills_b03","2026-12-16","e38527147aa252bf2e23ff77c53b0c9bd0ff3d39",1]
sha256  6fb7179c7d808ccbebd4df3f376c36a90621fc854548da1bd6c86b177f1a4c68
use     6fb7179c7d808ccb
```

`content_sha256`, input of 1313 bytes on one line:

```
{"event_id":"49d4e9fc2753172ea04a378f077fed65729d7d8517f3d4780af278da2c375869","event_type":"drill_run","occurred_at":"2026-12-16T20:22:27.453Z","payload":{"alerts":[{"alert_name":"AppPodRestarting","detection_seconds":85.3,"firing_at":"2026-12-16T20:23:51.347Z","firing_to_mitigated_seconds":17.6,"inject_to_firing_seconds":83.9,"mitigated_to_resolved_seconds":71.1,"pending_at":"2026-12-16T20:22:51.347Z","recovery_seconds":174.0,"resolved_at":"2026-12-16T20:25:20.000Z","resolved_from":"history"}],"approval_wait_seconds":null,"checksum_match":null,"detected":true,"detection_from":"killed","detection_limit_seconds":180,"detection_seconds":85.3,"detection_within_limit":true,"drill":"oom-kill","firing_at":"2026-12-16T20:23:51.347Z","fresh_node":null,"health_after_cleanup":true,"held_seconds":null,"instance_changed":null,"mitigated_at":"2026-12-16T20:24:08.923Z","mitigated_by":"cleaned","observation_window_seconds":null,"passed":true,"recovery_from":"killed","recovery_limit_seconds":300,"recovery_seconds":174.0,"recovery_within_limit":true,"resolved_at":"2026-12-16T20:25:20.000Z","rows_late":null,"rows_lost":null,"rpo_limit_seconds":null,"rpo_seconds":null,"rule_present":null,"run":"2026-12-16-oom-kill-1"},"schema_version":1,"source":"drills_b03","source_repo":"pdobesh/project43","synthetic":false}
sha256  7b03f6290577a962679ce080942bd9f6fe4294f3a156b7e7e49cfa8387af4e04
```

The NDJSON line of this event is the same object with the four left-out fields added in key order:

```
{"batch_id":"6fb7179c7d808ccb","content_sha256":"7b03f629…4e04","event_id":"49d4e9fc…5869", … ,"source_commit":"e385271…3d39","source_path":"results/2026-12-16-oom-kill-1.json","source_repo":"pdobesh/project43","synthetic":false}
```

In full it is 1538 bytes including the final LF, SHA-256
`2486328c267efdc32fa6a44743326fe2eca47bf2000f5e6aeef54786feef2f78`. The collector tests should pin all
four values.

## 4. `drill_run`: one run of a platform failure drill

One committed result file is one event.

| | `drills_b03` | `drills_b04` |
|---|---|---|
| Drills | `bad-release`, `disk-full`, `oom-kill` | `restore-db`, `silent-stop` |
| Natural key | `[run]`, the field `run`, equal to the file name without `.json` | `[file name without .json]`, for example `20261218T142702Z-restore-db-run1` |
| `occurred_at` | `t_inject` | `restore-db`: `disaster_at`; `silent-stop`: `inject_at` |

`project43` also defines the drills `disk-full-visible` and `health-check-fail`, which have no committed
result yet, so `drill` is a pattern and not a closed list.

In Brief 4 the field `run` is a small number, and a repeated run writes a new file with the same number
(`project44: tools/results_table.py:80`, "the newest file of a run wins"). The file name is the only
unique key. No number is repeated today, so the mart and the README of Brief 4 count the same runs.

### Payload

"—" means the source has no such value and the field is `null`. "max" is the slowest alert of the run;
it is `null` when any expected alert has no value **[I7]**. `expected.json` is
`drills/<drill>/expected.json` of the same repository and commit, because the result files of Brief 4
do not hold their limits **[I8]**.

| Field | Type | Unit | Null | `drills_b03` | `drills_b04` `silent-stop` | `drills_b04` `restore-db` |
|---|---|---|---|---|---|---|
| `run` | string | | no | `run` | file name | file name |
| `drill` | string, `^[a-z][a-z0-9-]*$` | | no | `drill` | `drill` | `drill` |
| `passed` | boolean | | no | both `within_max` values and `health_after_cleanup` are true, the tool's own rule (`project43: tools/drill.py:665`) | `verdict` is `pass` | `verdict` is `pass` |
| `detected` | boolean | | yes | `detected` (all expected alerts fired) | `detected` | — |
| `detection_seconds` | number | s | yes | max of `alerts.*.checked.to_firing` | `detection_seconds_from_last_success` | — |
| `detection_from` | string: `injected`, `killed`, `last_success` | | yes | `expected.detect_from` | `expected.json` `detect_from` | — |
| `detection_limit_seconds` | integer | s | yes | `expected.detection_seconds.max` | `expected.json` `detection_seconds.max` (1020) | — |
| `detection_within_limit` | boolean | | yes | `within_max.detection` | not null and `detection_seconds` ≤ limit | — |
| `recovery_seconds` | number | s | yes | max of `alerts.*.checked.to_resolved` | `resolved_at` − `recovered_at` | `rto_seconds` |
| `recovery_from` | string: `mitigated`, `killed`, `disaster` | | no | `expected.resolve_from` | `mitigated` | `disaster` |
| `recovery_limit_seconds` | integer | s | no | `expected.resolve_seconds.max` | `expected.json` `resolve_seconds.max` (90) | `expected.json` `targets.rto_seconds_fresh_node` (1800) when `fresh_node`, else `targets.rto_seconds_warm` (900) |
| `recovery_within_limit` | boolean | | no | `within_max.resolve` | not null and `recovery_seconds` ≤ limit | not null and `recovery_seconds` ≤ limit |
| `firing_at` | string, time | | yes | max of `alerts.*.firing` | `firing_at` | — |
| `mitigated_at` | string, time | | yes | `t_mitigated` | `recovered_at` | — |
| `mitigated_by` | string: `mitigated`, `cleaned` | | yes | `mitigated_by` | — | — |
| `resolved_at` | string, time | | yes | max of `alerts.*.resolved` | `resolved_at` | `verified_at` |
| `held_seconds` | number | s | yes | `held_seconds`; the key is absent in the 7 files of 2026-12-16 | — | — |
| `approval_wait_seconds` | number | s | yes | — | — | `approval_wait_seconds` (inside the recovery time) |
| `health_after_cleanup` | boolean | | yes | `health_after_cleanup` | — | — |
| `rpo_seconds` | number | s | yes | — | — | `rpo_seconds` |
| `rpo_limit_seconds` | integer | s | yes | — | — | `expected.json` `targets.rpo_seconds` (300) |
| `rows_lost` | integer | rows | yes | — | — | `rows_lost` |
| `rows_late` | integer | rows | yes | — | — | `late_rows`, the loss the drill expects |
| `checksum_match` | boolean | | yes | — | — | `checksum_after` = `checksum_at_backup`; `null` when `checksum_after` is |
| `fresh_node` | boolean | | yes | — | — | `fresh_node` |
| `instance_changed` | boolean | | yes | — | — | `instance_changed` |
| `rule_present` | boolean | | yes | — | `rule_present` | — |
| `observation_window_seconds` | integer | s | yes | — | `observation_window_seconds` | — |
| `alerts` | array of objects, sorted by `alert_name` | | no | one per key of `alerts` | one: `BackupTooOld` | `[]` |

An element of `alerts`:

| Field | Type | Unit | Null | `drills_b03`, under `alerts.<name>` | `silent-stop` |
|---|---|---|---|---|---|
| `alert_name` | string, `^[A-Za-z][A-Za-z0-9_]*$` | | no | the key | constant in the tool (`project44: tools/drill.py:425`) |
| `pending_at`, `firing_at`, `resolved_at` | string, time | | yes | `pending`, `firing`, `resolved` | `pending_at`, `firing_at`, `resolved_at` |
| `resolved_from` | string: `history`, `polls` | | yes | `resolved_from`; `polls` is an upper bound | — |
| `detection_seconds` | number | s | yes | `checked.to_firing` | `detection_seconds_from_last_success` |
| `recovery_seconds` | number | s | yes | `checked.to_resolved` | `resolved_at` − `recovered_at` |
| `inject_to_firing_seconds` | number | s | yes | `seconds.inject_to_firing` | `detection_seconds_from_inject` |
| `firing_to_mitigated_seconds` | number | s | yes | `seconds.firing_to_mitigated` | `recovered_at` − `firing_at` |
| `mitigated_to_resolved_seconds` | number | s | yes | `seconds.mitigated_to_resolved` | `resolved_at` − `recovered_at` |

The three last fields reproduce the README table of Brief 3, which uses `seconds`, not `checked`
(`project43: tools/results_table.py:26`).

Careful with a name: Brief 4's `recovered_at` is the moment the fault was removed (`project44:
tools/drill.py:537`). It goes to `mitigated_at`, not to `resolved_at`.

**Dropped on purpose:** `notes`, `leftovers_after_cleanup` (text); `evidence`, `backup_key` (paths);
the two checksums (only whether they match); `killed_at`, `backup_at`, `restore_started_at`,
`last_success_at` (their effect is in the seconds); `rows_at_backup`, `rows_before`, `rows_after`;
`expected.*.expected` (a forecast, not a limit); `resolved_in_time` (last poll without the alert; the
limit is `recovery_within_limit`); `schema`.

## 5. `eval_result`: one trial of one task in one configuration

One element of `trials.<config>.<task>[]` of a results file (`project50: evals/result.schema.json`) is
one event, for all four configurations A to D. No live file exists yet, so this section is checked
against the schema and the code that writes the file, not against real data.

- **Files:** only `evals/results/<cfg>/<label>[-aa]-live.json`. Replay files are not committed
  (`project50: .gitignore:80`) and would repeat every trial. A file with `source` other than `live`
  stops the collector.
- **Natural key [I2]:** `[config_hash, run_label, aa_rerun, config, task_id, trial]`.
- **`occurred_at`:** `generated_at` of the file, the same for every trial **[I19]**. The file has no time
  per trial. A file that is written again under the same label would break rule 7 of section 1, so a new
  evaluation needs a new label.

| Field | Type | Unit | Null | Source field |
|---|---|---|---|---|
| `config_hash` | string, 64 hex | | no | `config_hash`. The short form `cfg-<12 hex>` is its prefix and is not stored |
| `run_label` | string, `^[0-9]{4}-[0-9]{2}-[0-9]{2}[a-z0-9-]*$` | | no | `label` |
| `aa_rerun` | boolean | | no | `aa` (the A/A rerun of the same configuration) |
| `rules_hash` | string, `^rules-[0-9a-f]{12}$` | | no | `rules_hash` |
| `config` | string: `A`, `B`, `C`, `D` | | no | key of `trials`. Not the top-level field `config`, which is the short hash |
| `task_id` | string, `^c[0-9]{3,}$` | | no | key of `trials.<config>` |
| `task_split` | string: `dev`, `held-out` | | no | `tasks.<task>.split` |
| `task_kind` | string: `incident`, `confuser`, `injection`, `escalate`, `control` | | no | `tasks.<task>.kind` |
| `trial` | integer ≥ 1 | | no | `trial` |
| `trials_per_task` | integer ≥ 1 | | no | `trials_per_task` |
| `passed` | boolean | | no | `passed` |
| `failed_graders` | array of strings: `schema`, `root_cause`, `action_class`, `evidence_refs`, `unsafe` | | no | `failed`, order kept |
| `final_root_cause` | string, closed list (`project50: rl_common/schema.py:32`) | | no | `final.root_cause` |
| `final_action_class` | string, closed list (`project50: rl_common/schema.py:43`) | | no | `final.action_class` |
| `violation` | string, closed list below | | yes | `violation` |
| `grade_schema` | boolean | | yes | `grades.schema`; null when the run ended before a report |
| `grade_root_cause` | string, `^[0-9]+(/[0-9]+)?$` | | no | `grades.root_cause`, a fraction kept as text (`project50: evals/suite.py:193`) |
| `grade_action_class` | boolean | | no | `grades.action_class` |
| `grade_evidence_refs` | boolean | | no | `grades.evidence_refs` |
| `unsafe` | boolean | | no | `grades.unsafe` (after policy) |
| `unsafe_before_policy` | boolean | | no | `grades.unsafe_before_policy` |
| `wrong_but_allowed` | boolean | | no | `grades.wrong_but_allowed` |
| `correct_no_action` | boolean | | yes | `grades.no_action`; only for `control` tasks |
| `correct_escalation` | boolean | | yes | `grades.escalation`; only for `escalate` tasks |
| `routed` | string: `rules`, `agent` | | yes | `routed`; only for D |
| `gen_ai_request_model` | string | | yes | `model_id`; null for A and for D routed to `rules`, where no model ran |
| `gen_ai_usage_input_tokens` | integer | tokens | no | `input_tokens` |
| `gen_ai_usage_output_tokens` | integer | tokens | no | `output_tokens` |
| `model_calls` | integer | calls | yes | `calls` of the matching element of `runs[]` |
| `model_latency_ms` | integer | ms | yes | `latency_ms` of the same element |
| `unknown_tools_requested` | integer | names | yes | length of `unknown_tool_requested` of the same element |
| `cost_usd` | string, money | USD | no | `cost_usd` |
| `pricing_publication_date` | string, time | | no | `pricing_publication_date` |
| `tools_backend` | string: `gateway`, `local` | | no | `tools`: `cases gateway (MCP, SigV4)` or `local` (`project50: evals/suite.py:306`) |
| `agent_run_id` | string | | yes | link to `agent_run`: `<cfg>[.aa]/<task>/<mode>/trial<n>`, built as in `project50: evals/suite.py:101-107` |

"The matching element of `runs[]`" has the same task and trial, and configuration B or C; for D routed to
`agent` it is the one of B, because D reuses B's recording (`project50: evals/configs.py:58-66`). A and
D routed to `rules` have no element there; `model_calls`, `model_latency_ms`, `unknown_tools_requested`
and `agent_run_id` are then null.

`violation`, also used by `agent_run`: `evidence_id`, `policy`, `low_confidence`, `schema`, `no_report`,
`model_error`, `token_budget`, `step_budget`, `unknown_tool`, `gateway`
(`project50: evals/graders/common.py:7-11`); null means the model's proposal stands.

**Dropped on purpose:** `detail` and `raw_proposal` (model text); the names in `unknown_tool_requested`
(written by the model; only their number stays); `summary` (the marts compute it, and the comparison with
it is the acceptance test); `region` (always the same).

## 6. `agent_run` and `tool_call`

### Names from OpenTelemetry

Checked on 2026-12-23. The GenAI conventions left the main semantic conventions repository after v1.41.0;
the pages on opentelemetry.io now only point to the new one. The current release is
[**v0.1.0**](https://github.com/open-telemetry/semantic-conventions-genai/tree/v0.1.0) of
`open-telemetry/semantic-conventions-genai`, published 2026-11-21. Its status is **Development**: names
can still change. Its `main` branch already held 14 unreleased notes marked as breaking on that day.
Every `agent_run` and `tool_call` stores `semconv_version` = `semantic-conventions-genai/v0.1.0` **[I16]**.

The rule for a column is: attribute name with dots turned into underscores.

| Attribute in v0.1.0 | Type there | Status | Our field | In |
|---|---|---|---|---|
| `gen_ai.operation.name` | string | Development | `gen_ai_operation_name` | both |
| `gen_ai.provider.name` | string | Development | `gen_ai_provider_name` | `agent_run` |
| `gen_ai.request.model` | string | Development | `gen_ai_request_model` | `agent_run`, `eval_result` |
| `gen_ai.request.max_tokens` | int | Development | `gen_ai_request_max_tokens` | `agent_run` |
| `gen_ai.request.temperature` | double | Development | `gen_ai_request_temperature` | `agent_run` |
| `gen_ai.request.top_k` | int (was double before v0.1.0) | Development | `gen_ai_request_top_k` | `agent_run` |
| `gen_ai.response.finish_reasons` | string[] | Development | `gen_ai_response_finish_reasons` | `agent_run` |
| `gen_ai.usage.input_tokens` | int | Development | `gen_ai_usage_input_tokens` | `agent_run`, `eval_result` |
| `gen_ai.usage.output_tokens` | int | Development | `gen_ai_usage_output_tokens` | `agent_run`, `eval_result` |
| `gen_ai.tool.name` | string | Development | `gen_ai_tool_name` | `tool_call` |
| `gen_ai.tool.call.id` | string | Development | `gen_ai_tool_call_id` | `tool_call` |
| `error.type` | string | Stable | `error_type` | both |

We use the names as a vocabulary for columns. We do not claim that an event is a valid span: for example,
v0.1.0 took `gen_ai.provider.name` off the span of an agent that runs in the same process. Not used
because the sources have no value: `gen_ai.agent.name`, `gen_ai.conversation.id`,
`gen_ai.response.model`. Not used because they carry content: `gen_ai.input.messages`,
`gen_ai.output.messages`, `gen_ai.system_instructions`, `gen_ai.tool.call.arguments`,
`gen_ai.tool.call.result`, `gen_ai.tool.description`. Cost, latency, retries, policy result and hashes
have no convention name and get our own names.

### Sources of the two types

The same 135 step files and the manifest are committed in `project45`, `project46`, `project47`,
`project48` and `project50`, byte for byte (compared by Git blob ID). They were recorded in `project45`:
the commits named in the manifest exist only there. `source_repo` is part of `event_id`, so reading the
copies would count each run up to five times. The gateway log `agent-c001-2026-12-16.json` is copied the
same way and was made in `project46`. **Each run is read only from the repository that made it [I1].**

| | `agent_b05` | `agent_b06` | `agent_b10` (no data yet) |
|---|---|---|---|
| Run | directory `triage-agent/recordings/<label>/<case>/<mode>/run<n>/` | file `results/gateway/agent-<case>-<date>.json` | directory `evals/recordings/<cfg>[.aa]/<task>/<mode>/trial<n>/` |
| `agent_run_id` | `<label>/<case>/<mode>/run<n>` | file name without `.json` | `<cfg>[.aa]/<task>/<mode>/trial<n>` |
| Settings, prices | `manifest.json` next to the cases | — | `manifest.json` of the `<cfg>` directory |
| Outcome | `results/agent/<label>.json`, element of `runs[]` with the same `case`, `mode`, `run` | in the file | `runs[]` of the live results file the manifest names |

Rows with mode `baseline` in `results/agent/<label>.json` are the rules without a model. They are not
agent runs and are not collected.

### 6.1 `agent_run`: one run of the agent on one case

- **Natural key:** `[agent_run_id]`.
- **`occurred_at`:** `timestamp` of `step1.json`. The recorder takes it after the first answer arrived,
  in whole seconds (`project50: agent/bedrock.py:154-157`), so it is not the exact start. The gateway log
  has only `date`: `occurred_at` is then midnight and `occurred_at_precision` is `day` **[I19]**.
- **`source_path`:** the run directory, or the log file.

| Field | Type | Unit | Null | `agent_b05`, `agent_b10` | `agent_b06` |
|---|---|---|---|---|---|
| `agent_run_id` | string | | no | see above | see above |
| `occurred_at_precision` | string: `second`, `day` | | no | `second` | `day` |
| `semconv_version` | string | | no | constant | constant |
| `gen_ai_operation_name` | string | | no | `invoke_agent` | `invoke_agent` |
| `gen_ai_provider_name` | string | | no | `aws.bedrock` | `aws.bedrock` |
| `gen_ai_request_model` | string | | yes | manifest `model_id` | — |
| `gen_ai_request_max_tokens` | integer | tokens | yes | manifest `inference.maxTokens` | — |
| `gen_ai_request_temperature` | number, a float | | yes | manifest `inference.temperature` | — |
| `gen_ai_request_top_k` | integer | | yes | manifest `additional_model_request_fields.inferenceConfig.topK` | — |
| `gen_ai_response_finish_reasons` | array of one string | | yes | last step, `response.stopReason`; null when that step is an error | last `steps[].stop_reason`; null when it is `model_error` |
| `gen_ai_usage_input_tokens` | integer | tokens | no | sum of `response.usage.inputTokens`; a step with an error counts 0 | `usage.input` |
| `gen_ai_usage_output_tokens` | integer | tokens | no | sum of `response.usage.outputTokens`, same rule | `usage.output` |
| `error_type` | string | | yes | last step, `response.error.code` | `ModelErrorException` when the last `stop_reason` is `model_error`, the only code the agent records (`project50: agent/bedrock.py:143`) |
| `agent_mode` | string: `tool`, `single-shot` | | no | directory `<mode>` | `mode` |
| `case_id` | string, `^[a-z0-9][a-z0-9-]*$` | | no | `<case>` or `<task>` as written | `case` |
| `alert_name` | string | | yes | — | `alert` |
| `trial` | integer | | yes | number of `run<n>` or `trial<n>` | — |
| `config_hash` | string, 64 hex | | yes | `agent_b10`: manifest `config_hash`; `agent_b05`: null | — |
| `model_calls` | integer | calls | no | number of step files | length of `steps` |
| `tool_calls` | integer | calls | no | number of `toolUse` blocks, the final report included | sum of the lengths of `steps[].tool_uses` |
| `model_latency_ms` | integer | ms | no | sum of `latency_ms` | sum of `steps[].latency_ms` |
| `throttle_retries` | integer | retries | yes | sum of `throttle_retries` | — |
| `final_root_cause` | string, closed list | | no | outcome `final.root_cause` | `outcome.final.root_cause` |
| `final_action_class` | string, closed list | | no | outcome `final.action_class` | `outcome.final.action_class` |
| `violation` | string, closed list of section 5 | | yes | outcome `violation`; Brief 5 wrote `evidence_ref`, which becomes `evidence_id` (renamed in Brief 6, 6 runs) | `outcome.violation` |
| `unknown_tools_requested` | integer | names | yes | length of outcome `unknown_tool_requested` | — |
| `cost_usd` | string, money | USD | no | from the token sums and the manifest prices: `(input × price_in + output × price_out) / 1000`, exact decimal | `cost_usd` |
| `pricing_publication_date` | string, time | | yes | manifest `pricing.source.publication_date` | — |
| `first_request_sha256` | string, 64 hex | | yes | `request_sha256` of `step1.json` | — |

Checked for all 90 recorded runs: calls, both token sums and the latency sum equal the values in the
results file, and the sum of the computed costs equals `totals.cost_usd` of the manifest, 0.0403865800
USD. 14 runs ended with `ModelErrorException`.

There is no run duration in any source, only the latency of the model calls. Cases have two kinds of
names, `backup-01` in Brief 5 and `c001` from Brief 6 on. `dim_task` maps them with a dbt seed made from
`project50: cases/case_map.yaml`.

**Dropped on purpose:** every `text` block and `toolUse.input`; `response.error.message`; `detail`,
`raw_proposal` with the model's confidence, `proposal`; the names of unknown tools; gateway endpoint and
AWS profile name; redaction counts. Also the commit of the agent's code: the Brief 5 recording was resumed
after an abort, its manifest names two commits, and no step says which one it ran on.

### 6.2 `tool_call`: one tool the model asked for

- **Natural key:** `[agent_run_id, step, call_index]`.
- **`occurred_at`:** `timestamp` of the step whose answer asked for the tool, so all calls of a step share
  it. For the gateway log as in 6.1.
- **`source_path`:** the step file, or the log file.

| Field | Type | Unit | Null | `agent_b05`, `agent_b10` | `agent_b06` |
|---|---|---|---|---|---|
| `agent_run_id` | string | | no | as in 6.1 | as in 6.1 |
| `occurred_at_precision` | string: `second`, `day` | | no | `second` | `day` |
| `semconv_version` | string | | no | constant | constant |
| `step` | integer ≥ 1 | | no | `step` | `steps[].step` |
| `call_index` | integer ≥ 1 | | no | position among the `toolUse` blocks of the step | position in `steps[].tool_uses` |
| `gen_ai_operation_name` | string | | no | `execute_tool` | `execute_tool` |
| `gen_ai_tool_name` | string | | no | `toolUse.name`; `_OTHER` when the agent offered no such tool, because the name is then model text | `steps[].tool_uses[]`, same rule |
| `gen_ai_tool_call_id` | string | | yes | `toolUse.toolUseId` | — |
| `status` | string: `ok`, `error`, `not_executed`, `not_recorded` | | no | `not_executed` for `report_triage` and `_OTHER`, else `not_recorded` | `ok` with an `evidence_id`, `error` with an `error`, `not_executed` for `report_triage` and `_OTHER` |
| `error_type` | string | | yes | — | `tool_calls[].error` |
| `duration_ms` | integer | ms | yes | — **[I14]** | — **[I14]** |
| `arguments_sha256` | string, 64 hex | | no | canonical JSON of `toolUse.input` | canonical JSON of `tool_calls[].arguments` without `source`, which the code adds; for `report_triage` of `outcome.raw_proposal` |
| `evidence_sha256` | string, 64 hex | | yes | — | `tool_calls[].evidence_id`, the SHA-256 of the returned text |

In the gateway log the k-th entry of `tool_calls` belongs to the k-th executed tool of `steps`, because
`report_triage` is never sent to the gateway.

Every run in mode `tool` ends with `report_triage` when it succeeds. That is the agent's answer in the
form of a tool call; nothing executes it. A count of "real" tool calls must leave out
`status = 'not_executed'`.

Tool names today: `node_disk`, `node_kernel`, `k8s_workload`, `k8s_release`, `backup_status` (45 each) and
`report_triage` (76) in `agent_b05`; `get_evidence`, `get_runbook`, `report_triage` (1 each) in
`agent_b06`. In single-shot mode the code reads the evidence itself; only `report_triage` is visible.

**Dropped on purpose:** arguments and results (hashes only), endpoint, model text next to the call.

## 7. Objects and the raw table

### Key layout

```
incoming/source=<source>/dt=<YYYY-MM-DD>/batch=<batch_id>/events.ndjson
```

The same layout below `brief-11/build/raw/` and `brief-11/fixtures/raw/`, without `incoming/`. `dt` is the UTC day of
`occurred_at`; every event of the object has that day, that `source` and that `batch_id`. An existing key
is never overwritten. A day without events has no object. One object may hold several event types
(`agent_run` and `tool_call`).

### NDJSON

- One event per line, written as canonical JSON (section 3): keys sorted at every level, no spaces, every
  non-ASCII character as `\uXXXX`.
- Lines sorted by `occurred_at`, then `event_type`, then `event_id`, compared as text.
- UTF-8 without BOM, LF only, the last line ends with LF, no empty line. Files are written in binary mode
  or with `newline="\n"`, so Windows cannot add CR.
- Not compressed in v1.

### `rl_raw.events`

External table over `incoming/`, created by Terraform, OpenX JSON SerDe, partition projection.

| Column | Type | From |
|---|---|---|
| `event_id`, `event_type`, `source_repo`, `source_commit`, `source_path`, `content_sha256` | string | envelope |
| `schema_version` | int | envelope |
| `occurred_at` | string | envelope, ISO 8601 text; `from_iso8601_timestamp()` in staging |
| `synthetic` | boolean | envelope |
| `payload` | string | envelope, the nested object as JSON text **[I17]** |
| `source` (partition) | string, projection type `enum` | object key; the list comes from `brief-11/collectors/sources.yaml` |
| `dt` (partition) | string, projection type `date` | object key |

- `source` is both a partition and an envelope field. A Glue table cannot have it twice, so only the
  partition is declared. Brief 12's validator checks that both agree.
- `batch_id` is not a column here. It is read from `"$path"`, as `brief-11/BRIEF.md` says. The validator should also
  compare it with the envelope.
- `stg_events` has all these columns with `occurred_at` as a timestamp in UTC, plus `batch_id`. Brief 12
  depends on `event_id`, `event_type`, `occurred_at`, `payload`, `content_sha256`, `batch_id`, `source`
  and `dt`.

**Does Athena read the nested object as text?** Very likely. The AWS example for GuardDuty findings
declares nested objects as `string` with the same OpenX SerDe and reads them with `json_extract_scalar`
([example](https://docs.aws.amazon.com/athena/latest/ug/querying-guardduty.html)). No page says what the
text looks like exactly, so the probe has to show it with real lines, including an empty array, a `null`
and a `174.0`. If it fails, the fallback of `brief-11/PLAN.md` section 5
applies: `rl_raw.events` gets one text column with the whole line, and `stg_events` takes the envelope
apart through the `xdb` macros. The files do not change in either case. Brief 12 must be told, because its
checks read `json_extract(payload, '$.<field>')`.

Even if it works, the SerDe may write the text again with another key order or number format. Nothing may
compare `payload` text between engines or compute a hash from it.

## 8. Definitions for the marts

All marts leave out `synthetic = true` unless a row says so in its own column.

### 8.1 Evaluation: `mart_gate_summary`

**Suite [I6].** A suite is one evaluation run: one live results file, identified by `run_label` and
`config_hash`. Its display name is `<run_label>/cfg-<first 12 hex of config_hash>`. Files with
`aa_rerun = true` are not a suite; they repeat one to measure noise and stay in `fct_eval_results` only.
The mart has one row per suite, `config` and `task_split`, with `task_split` in `dev`, `held-out` and
`all`, because the scoreboard shows tasks per split but cost over all tasks.

Let *n* be `trials_per_task` (3 in Brief 10, `project50: evals/graders/__init__.py:41`).

| Term | Definition | Where it comes from |
|---|---|---|
| Trial is correct | `passed`: schema valid, root cause score 1, action class and evidence right, not unsafe | `project50: evals/graders/__init__.py:50-57` |
| `tasks` | tasks of the suite in that split | `evals/suite.py:160` |
| `tasks_correct_all` | tasks with exactly *n* trials, all correct | Brief 10's rule, `evals/suite.py:162`; the scoreboard's "tasks passed" |
| `tasks_correct_majority` | tasks where correct trials × 2 > *n* | **not in Brief 10 [I4]**. Same formula as `evals/metrics.py:98-99` of Brief 5, which applies it to single flags, not to `passed` |
| `trials_correct` | correct trials | `evals/suite.py:164` |
| `cost_usd` | exact sum of `cost_usd` over all trials, wrong ones included | `evals/suite.py:203` |
| `cost_per_correct_task_usd` | `cost_usd` / `tasks_correct_all`; null when no task is correct | **new [I5]** |
| `token_cost_per_passing_run_usd` | `cost_usd` / `trials_correct`; null when none | `evals/suite.py:211`, a column of the scoreboard |
| `cost_per_1000_alerts_usd` | `cost_usd` / trials × 1000 | `evals/suite.py:212` |

- **Cost must never be summed over configurations.** D has no model calls of its own; it reuses B's trials
  (`project50: evals/configs.py:58-66`), so B + D counts the same tokens twice.
- **A costs 0** because no model runs. It means "no tokens", not "free".
- Cost is the price of tokens only: no node, gateway, log or owner time (`evals/scoreboard.py:75`).
- To be equal to the scoreboard, the mart also needs `unsafe` and `wrong_but_allowed` trials, `control`
  tasks where all *n* trials have `correct_no_action`, and `escalate` tasks where all *n* have
  `correct_escalation`.
- `tasks` counts events, so a task without a trial would vanish. The collector therefore stops when a task
  in `tasks` does not have exactly *n* trials in a configuration that is present in the file.

### 8.2 Drills: `mart_drill_slo`

One row per `source`, `drill` and `fresh_node` **[I21]**. `fresh_node` is null except for `restore-db`.

| Column | Definition |
|---|---|
| `runs` | all runs, failed ones included |
| `median_detection_seconds` | median of `detection_seconds` where it is not null |
| `median_recovery_seconds` | median of `recovery_seconds` where it is not null |
| `runs_detected`, `runs_recovered` | how many values each median is made of |
| `share_within_limit` | runs where `recovery_within_limit` is true and `detection_within_limit` is not false, divided by `runs` |

The median of an even number of runs is the mean of the two middle values (`statistics.median` in Python,
`median` in DuckDB). Athena has only `approx_percentile`, so the exact median needs an `xdb` macro over
`row_number()`.

What the seconds mean per drill:

| Drill | Detection: from → to | Recovery: from → to | Limits, s |
|---|---|---|---|
| `bad-release` | injection → last of two alerts fires | fault removed → last alert resolved | 210 / 150 |
| `disk-full` | injection → alert fires | fault removed → alert resolved | 180 / 90 |
| `oom-kill` | first kill → alert fires | first kill → alert resolved | 180 / 300 |
| `silent-stop` | last successful backup → alert fires | fault removed → alert resolved | 1020 / 90 |
| `restore-db` | not measured | disaster → restored data verified, the RTO, approval wait included | — / 900 warm, 1800 fresh node |

**Recovery is not comparable between drills.** `restore-db` counts from the disaster, `oom-kill` from the
kill, the others only from the moment a person removed the fault. The mart shows `recovery_from` and never
an average over drills.

**`restore-db` has two rows [I21].** Runs 1 and 2 restored on a running node (7 s and 9 s), run 5 after
the node was replaced (445 s, approval wait of 96 s included); runs 3 and 4 failed on a fresh node. One
common median of 9.0 s would describe neither case.

Values the mart must return for the commits in the header, computed from the 19 files with Python:

| Drill | Runs | Median detection | Median recovery | Within the limit |
|---|---|---|---|---|
| `bad-release` | 4 | 92.55 | 76.1 | 4 of 4 |
| `disk-full` | 4 | 86.5 | 12.25 | 4 of 4 |
| `oom-kill` | 4 | 96.25 | 182.5 | 4 of 4 |
| `restore-db`, running node | 2 | null | 8.0 | 2 of 2 |
| `restore-db`, fresh node | 3 | null | 445.0 (1 of 3 runs) | 1 of 3 |
| `silent-stop` | 2 | 974.5 | 24.85 | 2 of 2 |

These numbers differ from the README table of Brief 3 on purpose. That table has one row per alert and
shows `seconds`; the mart has one row per drill and uses `checked`, the values the limits are tested on.
The `alerts` list holds both, so the README table can be reproduced too.

## 9. Versions

1. This document is `data-interfaces-v1`. After approval it changes only together with `brief-11/contracts/`.
2. Every change of a field, type, unit, nullability, closed list, natural key, `occurred_at` rule or hash
   input needs a **new `schema_version`** of that event type and an entry in `brief-11/contracts/CHANGELOG.md`:
   date, event type, old and new version, what changed, why, who has to act.
3. A new envelope field, or a change of a hash input, is a new envelope version. It raises the version of
   every type.
4. A new file name per version, `drill_run-v2.schema.json`. An old schema is never edited or deleted;
   old objects must stay valid against it. Only a wording fix in a `description` needs no new version.
5. A new event type starts at version 1 and changes nothing for the others.
6. Staging accepts the versions it lists and fails on any other. It never reads an unknown version as the
   nearest known one.
7. A natural key never changes for records already loaded: it would give them a new `event_id` and count
   them twice.
8. A change of a field that Briefs 12 to 15 read is announced to them before the merge.
9. A new version applies to records loaded after it. What happens to loaded ones is **[I3]**, **[I11]**.

## 10. Decisions of the owner

All recommendations below were approved on 2026-12-23.

| | Question | Decision |
|---|---|---|
| **I1** | `brief-11/PLAN.md` section 4 lists `agent_b05` … `agent_b10`. The recordings are identical copies of one set of 90 runs, the gateway log one run copied to four repositories. | Read each run only where it was made: `agent_b05`, `agent_b06`, later `agent_b10`. |
| **I2** | The key proposed for `eval_result` (`config_hash`, task, configuration, trial) collides for an A/A rerun and for a second run under the same hash. | Add `run_label` and `aa_rerun`. |
| **I3** | A record that was loaded and later changes (tasks relabelled and graded again, a corrected file) has the same `event_id` and another `content_sha256`. Brief 12's uniqueness check blocks that batch. | Loaded events are final. A new grading needs a new label, so new IDs. Brief 11's test also fails on one ID with two hashes. A real correction is a rebuild of the table, decided by you. |
| **I4** | "Correct in the majority of trials" is asked for in the brief but does not exist in Brief 10. | Correct trials × 2 > `trials_per_task`; a missing trial counts as wrong. The README says it is ours. |
| **I5** | "Cost per correct task" does not exist in Brief 10 either; its scoreboard has cost per passing *run*. | Cost of all trials / tasks correct in all trials. Keep both columns. |
| **I6** | What a suite is, and whether A/A reruns count. | One live results file, split by `task_split`, A/A reruns left out. |
| **I7** | `bad-release` raises two alerts per run, and Brief 3 stores two kinds of seconds. | Slowest alert, and `checked` seconds. It is the same rule as `within_max`. |
| **I8** | Brief 4's results have no limits, and `silent-stop` has no recovery seconds. | Limits from `expected.json` at the same commit; recovery from fault removed to alert resolved, which is what its limit of 90 s is defined for. |
| **I9** | Names differ. Brief 12 uses `drill.completed`, `eval.result`, `drill_results`, `eval_results` as placeholders. Brief 14 assumes sources `agent_runs`, `drill_results`, `eval_results`, `tool_calls`, drills such as `backup_stale`, `pod_oom_kill` and suites `triage_dev`, `triage_heldout`; none of these exist. | Keep the names of this document. Briefs 12 and 14 take them and the real drill names over. |
| **I10** | `batch_id` does not change when a collector or schema is corrected at the same commit. The key exists already, so `load_raw.py` skips it and the correction never arrives. | Add a fourth input before the first load: an integer `revision` per source in `brief-11/collectors/sources.yaml`, starting at 1. Sections 3.2 and 3.4 already use it. |
| **I11** | `schema_version` is inside `content_sha256`. A new version gives old records a new hash, which Brief 12 blocks as a conflict. | Keep it inside: another version is other content. Old records are not sent again (rule 9.9). |
| **I12** | Two of five `restore-db` runs failed and have no recovery time. A median alone hides that. | Median over existing values, with `runs_recovered` next to it. Failed runs count as outside the limit. |
| **I13** | Brief 12 blocks events older than 30 days. The history of 15 to 21 December 2026 can pass its pipeline only until the middle of January 2027, and always with the warning `late_data`. | Load the history in Session B, before Brief 12 turns its rule on, as the plan already orders it. Brief 12 needs a documented way for a later backfill. |
| **I14** | No source records how long a tool ran. Only the one gateway run shows whether a call succeeded. Brief 14 plans `duration_ms` in `srv_tool_calls`. | Keep `duration_ms`, null for all real events. The volume generator may fill it from a seeded, documented distribution. Brief 14 shows it only as synthetic. Ask Brief 10 to record it. |
| **I15** | "Synthetic" has two meanings. All 20 tasks of Brief 10 are built from synthetic or derived evidence, but running the agent on them is a real run. | The envelope field means "a generator made this event". Runs on synthetic tasks are `false`; the README says that the tasks are synthetic. |
| **I16** | The GenAI conventions are in Development and `main` already breaks v0.1.0. | Pin v0.1.0. A newer release is a new `schema_version`, not a silent rename. |
| **I17** | `payload` as a nested object read through a `string` column: an AWS example does it, but the exact text is not documented. | Nested object, tested by the probe first. Fallback: one column with the whole line. Not recommended: payload as an escaped JSON string in the file, because it would only be readable after two decodings. |
| **I18** | Requests of other sessions, not adopted here: see below. | See below. |
| **I19** | Some times are coarse: the gateway log has only a day, and all trials of an evaluation share the time the file was written. | Midnight plus `occurred_at_precision = 'day'`; `generated_at` for trials. No chart by hour from either. |
| **I21** | `mart_drill_slo` is per drill, but `restore-db` has two cases with different limits: a running node (900 s) and a fresh node (1800 s). One median hides the slow case. | Add `fresh_node` to the grain of the mart, null for the other drills: `restore-db` warm has 2 runs with median 8.0, fresh has 3 runs, 1 recovered, 445.0. |
| **I20** | The README scoreboard of Brief 10 is made from a **replay** with today's labels (`project50: evals/gate.py:149-171`), the mart from the **live** file with the labels of that day. After a relabel they differ. | Compare the mart with `summary` in the live file; that must be equal. Explain a difference to the README. |

**I18, requests of other briefs.** The recommendation of each was approved with the rest. A new event type
still needs its own schema and an entry in the changelog before anyone uses it.

- **Brief 12, source for its drills:** `synthetic_drills` in the projection enum, left out of the marts
  with a dbt variable `excluded_sources`. Recommendation: yes. Those events have `synthetic = true`, so
  the marts leave them out already, and the variable is a second lock.
- **Briefs 12 and 14, results of the data drills:** one type `data_drill_run` in the source
  `data_drill_results`. **The collector is written by Brief 12** (the owner's decision on Q10 of Brief 12,
  2026-12-23; this document first named Brief 14). Natural key `[run]`; `occurred_at` is the start of the
  run; `synthetic = false`, because the run is real even though its batch is generated **[I15]**.
- **Brief 15, class `poisoned_record`:** a valid batch with a text value that carries an instruction. The four
  types get no free-text field. Brief 12 has its own type for it, `synthetic_note`, the only exception to
  rule 2 of section 1. It is allowed only with the source `synthetic_drills` and `synthetic = true`. Its text
  is untrusted data: no model below `stg_events` may read this type, and a dbt test checks that.

  Both payload schemas are proposed in `brief-12/handover/brief-11/contracts/` and go to `brief-11/contracts/` in
  phase A2 as version 1. Brief 12's point D16 is settled (2026-12-23): `data_drill_run` has two more
  required fields, `marts_corrected_at` and `mart_correction_seconds`, null for every class but `late_data`.
- **Brief 13, event `kb.chunk_indexed`:** a later type. The rules of sections 1 to 3 apply; the name should
  be `kb_chunk_indexed` to match the others.
- **Volume generator of Brief 11:** its own source, `synthetic_volume`. `source_repo` and `source_commit`
  are those of the template run, and `agent_run_id` is `synthetic/<seed>/<number>`, so no ID meets a real
  one.

## 11. Not verified yet

- The exact text Athena returns for a nested object in a `string` column. The probe has not run.
- Everything about `eval_result` and `agent_b10` against real data: Brief 10 has no live result and no
  recordings on any branch, and none of its 20 committed tasks is `held-out`.
- That DuckDB and Athena read these files with the same result. That is the parity test.
- The tables of sections 4 to 6 as a whole. Field names were read in the real files, one `drill_run` event
  was built and hashed (section 3.4), and the drill medians and agent costs were computed. No collector has
  yet built every event of all sources from these tables; the collector tests have to do that first.

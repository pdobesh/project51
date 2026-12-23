# Changelog of the contracts

One entry per event type and version: what changed, why, who has to act. The rules are in
`data-interfaces-v1.md`, section 9. A schema file is never edited after its first load, only its
`description` texts. A change is a new file with the next version.

## 2026-12-23: first versions

| Schema | Old | New | From | Who has to act |
|---|---|---|---|---|
| `envelope` | none | 1 | Brief 11 | Every writer of raw events |
| `drill_run` | none | 1 | Brief 11 | Brief 11: `stg_drill_runs` |
| `eval_result` | none | 1 | Brief 11 | Brief 11: `stg_eval_results` |
| `agent_run` | none | 1 | Brief 11 | Brief 11: `fct_agent_runs`; Brief 14 reads it |
| `tool_call` | none | 1 | Brief 11 | Brief 11: `fct_tool_calls`; Brief 14 reads it |
| `data_drill_run` | none | 1 | Brief 12, copied unchanged from `brief-12/handover/brief-11/contracts/` | Brief 12: collector |
| `synthetic_note` | none | 1 | Brief 12, copied unchanged | No model below `stg_events` may read it |
| `kb_chunk_indexed` | none | 1 | Brief 13, copied unchanged from `brief-13/handover/brief-11/contracts/` | Brief 13: manifest; its source is added to `collectors/sources.yaml` before the first load |

Notes:

- `<event_type>-v1.schema.json` describes the payload only. `envelope-v1.schema.json` describes the
  fields around it, and all types of version 1 use it.
- The list of event types in the envelope holds `kb_chunk_indexed` from the start, so that the envelope
  needs no new version for it.
- `synthetic_note` is the only type with free text. The envelope allows it only with the source
  `synthetic_drills` and `synthetic = true`.
- The names `gen_ai_*` follow `semantic-conventions-genai/v0.1.0`, which has the status Development. A
  newer release is a new `schema_version` of `agent_run`, `tool_call` and `eval_result`.

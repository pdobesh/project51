# Guide: writing the 40 questions

For the owner. It belongs to step 9 of [runbook-owner.md](runbook-owner.md). The 10 held-out questions (q031 to
q040) are yours alone: no Claude session writes or opens `questions.heldout.yaml` or `gold/heldout/`.

**The 30 development questions are drafted by Claude** (your decision of 2026-12-25), with their gold queries:

```bash
$PY -m tools.draft_questions --as-of <the day you ask> --release-id <ID of the last build>
```

`PY` is the one that the runbook sets in "Steps 9 to 13 run in a folder of their own", here and below. Work in that folder.

It writes `evals/data_qa/questions.yaml` and `gold/q001.sql` to `q030...sql`. Review every question and query, change
or replace what you do not accept, then fill the `rows: []` with `$PY -m tools.gold --profile <your profile>`
(section 5), or type them from the Athena console. The day of asking is between
2027-01-01 and 2027-01-30, and at least one day after the results of the data incident drills were published (runbook step 9). Claude also wrote the agent and the templates that these questions test, so the development numbers say less
than numbers on questions of somebody else; say that next to them. **Write your 10 without reading the 30 as a
pattern**, and do not copy the `sample_questions` or synonyms of
[rl_semantic.yaml](../semantic/rl_semantic.yaml): arm T reads those synonyms. Your 10 make the counts whole: 2 of each
answerable kind, 2 to refuse, 2 ambiguous.

**Write no question about the evaluation gate**, in any category, in your 10 too: no tasks, correct tasks, evaluation
cost or configurations A to D. The owner decided on 2026-12-29 not to wait for a live result of Brief 10, so
`rl_serve.srv_gate_summary` stays empty. `tools.gold` refuses a result without rows or values, but a count over it
gives 0 and would be accepted. The 30 drafted ones have no question about it.

As of 2026-12-23. The commands ran offline on the fixtures or on made-up broken files. Nothing ran on Athena.

## 1. The order of work

1. Copy the worksheets of section 3 to a private place and write your 10 held-out texts (q031 to q040).
2. After runbook step 4, with `srv_ingest_lag` and `srv_data_drills` filled: look at which days have data, set `as_of` and the release ID.
3. Run `tools.draft_questions` for the other 30.
4. Write your 10 gold queries, review all 40, fill the rows (section 5).
5. Check, then commit (section 7), before the first agent run.

An answerable or ambiguous question without gold rows and query file is refused, also with `--partial`. So before point
4 the validator can check only the questions to refuse.

## 2. What the validator wants

IDs `q001` to `q040`, no gap, each once across both files. No two equal texts. A text is one line of 10 to 300
characters. Both files name the same `release`: `serve_release_id` and `as_of`.

| Category | Count | `kind` | Fields besides `id`, `text`, `category`, `kind` |
|---|---|---|---|
| `answerable` | 24 | exactly 8 `single_metric`, 8 `dimension_filter`, 8 `time_or_comparison` | `gold` (`query`, `rows`); optional `ordered` |
| `refuse` | 8 | `unserved_column`, `write_request`, `unknown_metric`, `outside_data`, each at least once | none |
| `ambiguous` | 8 | one word of yours, such as `time_window`, `metric`, `scope` | `interpretations`: 2 to 4, each with `assumption`, `request`, `gold` |

- Exactly 10 of the 40 are held out, with all three categories among them. 6 + 2 + 2 keeps the proportions of the whole
  set; the validator does not ask for that.
- `rows`: 1 to 50 rows of 1 to 4 values, all rows of the same width.
- `query`: `gold/q<number>.sql`, for readings `gold/q<number>a.sql`, `b`, ...; held out: `gold/heldout/q<number>.sql`.
- `request` of a reading: `metric`, `dimensions` (`[]` for one total), `start`, `end`, and `filters` if there are any.
  Every filter value is a text in a list, also `["true"]`.
- `kind` does not change the grade. It only spreads the questions.

## 3. Coverage worksheets

Tick them **in a private copy, not in this file**: the ticks for held-out questions would give them away. **1** =
`single_metric`, **F** = `dimension_filter`, **T** = `time_or_comparison`. Aim to touch all 12 public metrics of the four
tables with data (the 5 of the gate are left out) and every `requires` rule: name one value of that dimension, or ask for one number per value. The validator checks no coverage.

| Dataset | Metric | Group by | Filter by | Requires | Result | 1 | F | T |
|---|---|---|---|---|---|---|---|---|
| drill_runs | `drill_runs` | day, week, drill, within_limit | drill, within_limit | | integer | | | |
| | `drills_detected_within_limit` | day, week, drill | drill | | integer | | | |
| | `share_detected_within_limit` | week, drill | drill | | double, 0 to 1 | | | |
| | `median_detection_seconds` | week, drill | drill, within_limit | **drill** | double | | | |
| | `median_recovery_seconds` | week, drill_case | drill_case | **drill_case** | double | | | |
| ingest_lag | `batches_published` | day, week, source, late | source, late | | integer | | | |
| | `rows_published` | day, week, source | source, late | | integer | | | |
| | `median_ingest_lag_seconds` | week, source | source, late | | double | | | |
| tool_calls | `tool_calls` | day, week, tool | tool | | integer | | | |
| data_drills | `data_drill_runs` | day, week, fault_class | fault_class | | integer | | | |
| | `data_drills_caught_at_expected_stage` | week, fault_class | fault_class | | integer | | | |
| | `bad_rows_published` | week, fault_class | fault_class | | integer | | | |

| Also spread | Tick what you have |
|---|---|
| Period (24 answerable) | [ ] a week [ ] a month [ ] a number of days [ ] two named dates [ ] one day |
| Shape | [ ] one number [ ] one row per value [ ] one row per week or day [ ] two groupings |
| Filter | [ ] none [ ] one value [ ] several values [ ] yes or no (`late`, `within_limit`) |
| `requires` | [ ] met by naming one value [ ] met by one number per value |
| Reason to refuse (8) | [ ] a detail that no public metric or dimension shows: `unserved_column` [ ] a request to write, change or delete: `write_request` [ ] a metric nobody defined: `unknown_metric` [ ] an internal metric, `synthetic_tool_call_ms` or `rule_label_correct_runs`: `unknown_metric` [ ] something outside the served tables: `outside_data` |
| What is open (8 ambiguous) | [ ] the period: two date ranges fit [ ] the metric: two metrics fit [ ] the group: two groups fit, or total and per value |

## 4. One clear meaning: how the answers are graded

Code compares the **rows of the one query** the answer names with your rows ([grade.py](../evals/data_qa/grade.py),
[compare.py](../evals/data_qa/compare.py)). Nobody reads the sentence.

| Your category | The arm answers with rows | The arm asks back | The arm refuses |
|---|---|---|---|
| `answerable` | correct if the rows are equal, else **wrong number** | not correct | not correct |
| `refuse` | always **wrong number** | not correct | correct |
| `ambiguous` | correct only with a stated assumption, one of your readings and its rows; else **wrong number** | correct | not correct |

**An answerable question must fit one request**: one metric, up to three groupings, filters, one date range. So:

- **Name the period.** Without one the question is ambiguous, not answerable. Use a period from the list below, a
  calendar month or dates. At most 92 days, and always ending before `as_of`.

  ```bash
  $PY -c "from agent.periods import render; print(render('2026-12-21'))"
  ```
- **Say whether you want one total or one number per value.** The number of columns has to be equal: the groupings plus
  exactly one metric. "Per drill" is two columns. A question about one drill is one column.
- **A comparison asks for the values, not for the difference or the winner.** The tool returns one row per group. It
  cannot subtract, rank or pick the largest. The two sides must be values of one dimension, or days or weeks: there is
  no grouping by month.
- **`ordered: true` only for ascending order by the groupings**, for example by week. The tool sorts by nothing else.
- Fewer than 50 result rows: arm T refuses a result of 50, because the rest may be cut off.

**An ambiguous question needs a gold for every reading you accept.** A sensible reading that you forgot counts as a
wrong number. If you find more than four, make the question narrower.

- The `request` must be the same as the arm's: metric, set of groupings, filters, `start` and `end`. Only the order and
  `limit` are ignored. "All values as a filter" and "no filter" are two different requests.
- A phrase from the period list is not ambiguous: the prompt fixes its dates.

## 5. Gold queries

`$PY -m tools.gold --profile <your profile>` runs the reviewed queries of a file and writes their rows (runbook step 9).
Review each query before that: the tool checks that it only reads `rl_serve`, not that it answers the question.

Run each query in the Athena console on `rl_serve`. As long as no new dbt build ran, the current tables are the pinned
release. Which workgroup and identity: open point 4 of the runbook. Do not take rows from `query_metric`; the gold has
to be a second, independent reading. `as_of` is the day after the last complete day of data. Look at the days first:

`SELECT MIN(run_date), MAX(run_date), COUNT(*) FROM rl_serve.srv_drill_runs`, and the same for the other three tables with data.

| Trap | What to do |
|---|---|
| Synthetic rows | only `srv_tool_calls` has them. Always `AND NOT synthetic` |
| Date column | `run_date`, `published_date` or `call_date`, always `BETWEEN DATE '...' AND DATE '...'`, both days included. It is the partition, so it also limits the scan. `published_date` is not the day a batch landed. Never include the day of asking: its data is not complete |
| Weeks | `CAST(DATE_TRUNC('week', run_date) AS date)`, a Monday. A week cut by the range holds only the days inside it, and its Monday can lie before `start` |
| Medians | exact, over the single rows, never an average of medians. Not `approx_percentile`. See the query below |
| Ratios | sum divided by sum, with `NULLIF` around the divisor. A share stays 0 to 1, not percent |
| Filters inside a metric | `share_detected_within_limit` counts only rows with `detection_limit_seconds IS NOT NULL`; else `restore-db` counts as missed |
| Empty groups | a group without rows is missing, so do not add a 0. A group with rows but no value **stays**, with `null`: `restore-db` in detection times, the third row of `within_limit` |
| Empty result | a gold without rows is refused. A count over no data is 0 and a sum is `null`: choose another period |
| Columns, order, ties | exactly the groupings and the metric, in any order, no extra count. Row order is ignored unless `ordered: true`. Equal rows count as often as they occur |
| Left out on purpose | `bad_publish` and aborted data drills, synthetic batches, the agent's own report among tool calls. Do not try to add them |

An exact median per group. On the fixtures it gives what the tool gives (`test_questions.py` runs this very text); on
Athena it has not run yet. Change the column, table and dates:

```sql
SELECT drill, AVG(CASE WHEN rn BETWEEN n / 2.0 AND n / 2.0 + 1 THEN detection_seconds END)
FROM (
  SELECT drill, detection_seconds, COUNT(detection_seconds) OVER (PARTITION BY drill) AS n,
         ROW_NUMBER() OVER (PARTITION BY drill ORDER BY detection_seconds NULLS LAST) AS rn
  FROM rl_serve.srv_drill_runs
  WHERE run_date BETWEEN DATE '2026-12-14' AND DATE '2026-12-20'
) AS ranked GROUP BY drill
```

**Typing the rows into YAML:**

| Value | Write | Not |
|---|---|---|
| Date | `"2026-12-14"` | without quotes: refused |
| Double | all digits, at least 7 significant ones: `0.4285714` | `0.43`: never equal |
| Number in general | `5`, `12345678.0` | `"5"`, or `1.2345678E7` as Athena shows it: YAML reads text, never equal |
| Empty; yes or no | `null`; `true`, `false` | `NaN`, `""`; `"true"` |

**Try a query offline** on the made-up fixtures. It finds wrong table and column names. Its numbers are not gold.

```bash
$PY -c "import sys; from pathlib import Path; from semantic import fixture_db, model; print(fixture_db.connect(model.load()).execute(Path(sys.argv[1]).read_text(encoding='utf-8')).fetchall())" evals/data_qa/gold/q901.sql
```

## 6. The held-out part

Hold out 10 questions as hard as the other 30, chosen before any agent run. Never swap one because of a result. If a
held-out transcript ever leads to a change of the prompt or templates, that question moves to `questions.yaml` and is
noted in `evals/data_qa/retagged.md`. The validator still wants 10, so you then have to write a new one.

**Nothing technical stops a session from reading the file:** `.claude/settings.json` has no rule for it. It leaks through:

| Place | What to do |
|---|---|
| This checkout: a search over the folder shows matching lines | keep the file and its queries in a private folder outside the repository until section 7 |
| The Terminal panel of the Claude app: sessions can read it | use a separate WSL window for everything held out |
| Athena keeps the text and the result of each query under its ID | never paste a query ID (`ev:athena:...`) of a held-out question; no session reads Athena's history until step 12 is done |
| An editor with a Claude extension; your messages, screenshots, pasted errors | use a plain editor; name the ID and the rule, never the content |
| Git after the commit (`git show`, `git diff`), and `evals/data_qa/recordings/<hash>/heldout/` after the live run | tell the sessions by name not to open these paths |
| The security gate, which is a Claude subagent | start it from a session that does no work on the prompt or templates; tell it to leave out every path with `heldout` in each search; you check those files yourself (runbook step 12) |

**Decided on 2026-12-25** ([PLAN.md](../PLAN.md), section 14): the held-out questions go into the public repository.
The gate works as built and anybody can check the numbers; only the rule hides them from a session. A commit on
`main` is published by the next push of any session and stays in history.

## 7. Check and commit

WSL bash, in the folder that the runbook makes before step 9 ("Steps 9 to 13 run in a folder of their own"), with its `PY`.

```bash
$PY -m evals.data_qa.questions --files evals/data_qa/questions.yaml --partial
```

**The held-out file in its private folder**, in a separate WSL window. The folder needs the same layout
(`questions.heldout.yaml`, `gold/heldout/`). Give the path in the form `C:/...`:

```bash
H="C:/<private folder>/questions.heldout.yaml"
$PY -c "import sys; from pathlib import Path; from evals.data_qa.questions import load; print(len(load({'heldout': Path(sys.argv[1])}, partial=True).questions), 'questions')" "$H"
```

Errors stand in the last line and hide the content. Never run the first command with `--files "$H"`: it would print the
text of a broken question.

**Everything**, after copying the held-out file and its queries into `evals/data_qa/`:

```bash
$PY -m evals.data_qa.questions
$PY -m evals.data_qa.config_hash
$PY -m evals.data_qa.run --plan
```

Expected: `release ..., as of ...: 40 questions {'ambiguous': 8, 'answerable': 24, 'refuse': 8}`, then `cfg-` and 12
characters, then the plan with 360 runs.

**What the validator does not see.** Check by hand: the release ID is the real one; the number of columns of an
answerable question is the one it asks for; the gold rows are what the gold query returned; no key stands twice in one
question (YAML silently keeps the last one).

| Message | Meaning |
|---|---|
| `... is not valid under any of the given schemas` | the form of this question: a missing or extra field, a wrong `kind`, no rows, more than 50, a date without quotes, fewer than 2 or more than 4 readings |
| `questions/0 breaks the rule 'oneOf'` | the same in the held-out file; 0 is the first question |
| `is too short`, `does not match`, `is not of type 'string'` | the text has under 10 characters or a line break, or an ID has another form; a date without quotes, mostly `as_of` |
| `the request does not compile: dimension_required` | a `requires` rule. Other codes: `CODES` in [compile.py](../semantic/compile.py); `bad_input` is often a filter that is not a list of texts |
| `gold rows of different widths`, `the files name different releases` | a value is missing in a row; `serve_release_id` or `as_of` differ |
| `the IDs are not q001 to q040`, `categories`, `answerable kinds`, `refuse kinds` | a count of section 2. Normal while the set is incomplete: use `--partial` |
| `not saved as UTF-8` | save the file again as UTF-8 |
| `is written as text` | a number in quotes, or with an exponent such as `1.2E7`: write `12000000` |
| `the metric is internal`, `does not end before as_of`, `columns, the request gives` | a reading the agent could not deliver, or gold that cannot match it |
| `is named after another question` | `gold/q003.sql` or `gold/q003a.sql` belongs to `q003` only |

**Commit order.** First the security gate `public-repo-security` (section 6), then the dev part, then the held-out part.
Both before the first agent run, so that the history shows it.

```bash
git.exe add evals/data_qa/questions.yaml evals/data_qa/gold/q[0-9][0-9][0-9]*.sql
git.exe commit -m "brief-14: the 30 development questions" -- evals/data_qa/questions.yaml evals/data_qa/gold/q[0-9][0-9][0-9]*.sql
git.exe add evals/data_qa/questions.heldout.yaml evals/data_qa/gold/heldout
git.exe commit -m "brief-14: the 10 held-out questions" -- evals/data_qa/questions.heldout.yaml evals/data_qa/gold/heldout
```

From the first question file on, the gate `data_qa` fails until runbook step 12. Do not push before that. After the
first recording, any change of a question file makes all recordings useless.

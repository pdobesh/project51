# Evidence of the approved actions

**Empty: no action has run yet.** The files below come here on the day of the last action. How they are made, checked and
committed: `docs/runbook-action.md`, section 5.1.

| File | What it shows | Who writes it |
|---|---|---|
| `github-runs.txt` | every run of `data-action.yml`, also the rejected and failed ones and the two negative tests: title, link, time, end, and the line `started ...` or `refused: ...` of its log | GitHub, read with `gh` |
| `rows.json` | all rows of `rl_ops.ops_actions`, all 12 columns | Athena |
| `report.md` | the two times of every run | `triage_ops.action_report`, from `rows.json` |
| `verification.txt` | the batch of every succeeded action: its status, the rows deleted, the rows left, whether a build ran afterwards | Athena |
| `proposals/<proposal ID>.json` | the exact bytes that the owner read before the approval | copy of the stored object |
| `proposals/<proposal ID>-stored.json` | only for the first negative test: what lay in the bucket before the job compared the hash | copy of the stored object |
| `records/<batch ID>...-record.json` | every answer of the agent in these drills, also one that led to no action, and the live triage of `docs/runbook.md`, step 8 | `triage_agent.ask` |

**The approval belongs to the text:** the SHA-256 of a file in `proposals/` is in the title of its run and in the column
`proposal_sha256` of `rows.json`. The proposals of the negative tests are not in `rows.json`, because nothing started.

**Masking.** No file is changed after it was written, because then its hash or its meaning would no longer fit. `ask` masks the
record before it writes it, `proposal_store` refuses a proposal with private data, and the table holds only IDs, hashes, codes, times,
and the number and the user of the GitHub run, which are public there. The check of section 5.1 has to find nothing.

One person started, approved and checked every run, in their own lab.

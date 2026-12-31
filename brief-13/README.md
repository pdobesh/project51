# Brief 13: knowledge index pipeline

The lab's runbooks, postmortems, decision records and READMEs become a versioned vector index that is built like a
data pipeline: pinned input, repeatable chunks, a release gate, and a rollback that moves one pointer. **State,
2026-12-30: the pipeline ran in AWS. Version 2 is live; a release, a deletion, a rollback and a poisoning drill were
measured. The clean-up is not done: the stack stays until Briefs 15 and 14 are finished.** The demo of the assignment
did not come out as asked, see [Acceptance checks](#acceptance-checks).

The assignment is in [BRIEF.md](BRIEF.md), the plan in [PLAN.md](PLAN.md) (Czech), the main decision in
[ADR 0003](docs/adr/0003-own-index-pipeline.md).

## Results

<!-- results:start -->

### Baselines

Chunker `c1`: 980 chunks of 163 documents, about 106062 tokens.

| Queries | Arm | Recall at 5 (hit@5) | Section hit@5 | MRR@10 | nDCG@5 |
|---|---|---|---|---|---|
| tuning (30) | bm25 | 26 of 30 (69 to 96 %) | 11 of 18 (36 to 83 %) | 0.79 (0.66 to 0.91) | 0.71 (0.58 to 0.82) |
| tuning (30) | random | expected 3.0 of 30 (0 to 6) | expected 0.3 of 18 (0 to 2) | 0.06 (0.01 to 0.13) | 0.04 (0.00 to 0.10) |

Hits: exact 95 percent interval (Clopper-Pearson). MRR and nDCG: 95 percent bootstrap interval over the queries. Arm `random`: the exact expected number of hits, simulated means, and in brackets the range that holds 95 percent of random orders.

The 10 held-out queries were not scored in this run.

### Chunkers

#### Chunking experiment, commit `db32e6a52c10`

30 tuning queries, 163 reviewed documents, exact ranking with NumPy.

| Chunker | Arm | Chunks | Tokens embedded (new in this run) | Cost of the whole set, USD | Recall at 5 (hit@5) | Section hit@5 | MRR@10 | nDCG@5 |
|---|---|---|---|---|---|---|---|---|
| `c1` | vectors | 980 | 127097 (0) | 0.002669037 | 25 of 30 (65 to 94 %) | 12 of 18 (41 to 87 %) | 0.74 (0.60 to 0.87) | 0.68 (0.55 to 0.81) |
| `c1` | bm25 | 980 | none | 0 | 26 of 30 (69 to 96 %) | 11 of 18 (36 to 83 %) | 0.79 (0.66 to 0.91) | 0.71 (0.58 to 0.82) |
| `c1` | random | 980 | none | 0 | expected 3.0 of 30 (0 to 6) | expected 0.3 of 18 (0 to 2) | 0.06 (0.01 to 0.13) | 0.04 (0.00 to 0.10) |
| `fixed1` | vectors | 554 | 140365 (140365) | 0.002947665 | 25 of 30 (65 to 94 %) | 13 of 18 (47 to 90 %) | 0.72 (0.58 to 0.86) | 0.65 (0.52 to 0.77) |
| `fixed1` | bm25 | 554 | none | 0 | 28 of 30 (78 to 99 %) | 12 of 18 (41 to 87 %) | 0.73 (0.61 to 0.84) | 0.69 (0.57 to 0.79) |
| `fixed1` | random | 554 | none | 0 | expected 3.8 of 30 (1 to 7) | expected 0.5 of 18 (0 to 2) | 0.07 (0.02 to 0.14) | 0.05 (0.01 to 0.11) |
| `para1` | vectors | 579 | 123006 (123006) | 0.002583126 | 26 of 30 (69 to 96 %) | 12 of 18 (41 to 87 %) | 0.79 (0.66 to 0.91) | 0.71 (0.58 to 0.83) |
| `para1` | bm25 | 579 | none | 0 | 29 of 30 (83 to 100 %) | 15 of 18 (59 to 96 %) | 0.76 (0.65 to 0.87) | 0.71 (0.62 to 0.80) |
| `para1` | random | 579 | none | 0 | expected 3.8 of 30 (1 to 7) | expected 0.5 of 18 (0 to 2) | 0.07 (0.02 to 0.15) | 0.05 (0.01 to 0.11) |
| `doc1` | vectors | 163 | 115125 (115125) | 0.002417625 | 25 of 30 (65 to 94 %) | n/a | 0.73 (0.59 to 0.86) | 0.69 (0.56 to 0.82) |
| `doc1` | bm25 | 163 | none | 0 | 26 of 30 (69 to 96 %) | n/a | 0.76 (0.63 to 0.88) | 0.73 (0.61 to 0.85) |
| `doc1` | random | 163 | none | 0 | expected 1.6 of 30 (0 to 4) | n/a | 0.03 (0.00 to 0.09) | 0.02 (0.00 to 0.06) |

By the rule fixed before the first measurement (most hits at 5 of the arm `vectors` on the tuning queries; among the chunkers within one query of the best, the one with the fewest embedded tokens) the choice is `doc1`, with 25 of 30 hits and 115125 tokens; the best has 26 of 30.

Hits: exact 95 percent interval (Clopper-Pearson). MRR and nDCG: 95 percent bootstrap interval over the queries. Arm `random`: the expected number of hits, and the range that holds 95 percent of random orders.

New tokens in this run, queries included: 379034, 0.007959714 USD.
`doc1` leaves out the end of 2 documents: it stops at 24000 characters.

##### Held-out queries

10 queries, scored once, after the choice and for `doc1` only.

| Arm | Recall at 5 (hit@5) | Section hit@5 | MRR@10 | nDCG@5 |
|---|---|---|---|---|
| vectors | 8 of 10 (44 to 97 %) | n/a | 0.69 (0.44 to 0.91) | 0.63 (0.38 to 0.86) |
| bm25 | 9 of 10 (55 to 100 %) | n/a | 0.72 (0.49 to 0.93) | 0.64 (0.42 to 0.82) |
| random | expected 0.6 of 10 (0 to 2) | n/a | 0.03 (0.00 to 0.13) | 0.02 (0.00 to 0.10) |

BM25 has more hits than the vectors with: `c1` (26 against 25 of 30), `fixed1` (28 against 25 of 30), `para1` (29 against 26 of 30), `doc1` (26 against 25 of 30), the held-out queries (9 against 8 of 10).

#### Chunking experiment, commit `e4b4dedbb84d`

30 tuning queries, 163 reviewed documents, exact ranking with NumPy.

| Chunker | Arm | Chunks | Tokens embedded (new in this run) | Cost of the whole set, USD | Recall at 5 (hit@5) | Section hit@5 | MRR@10 | nDCG@5 |
|---|---|---|---|---|---|---|---|---|
| `c1` | vectors | 980 | 127097 (0) | 0.002669037 | 25 of 30 (65 to 94 %) | 12 of 18 (41 to 87 %) | 0.74 (0.60 to 0.87) | 0.68 (0.55 to 0.81) |
| `c1` | hybrid | 980 | none | 0 | 28 of 30 (78 to 99 %) | 13 of 18 (47 to 90 %) | 0.83 (0.72 to 0.93) | 0.77 (0.66 to 0.86) |
| `c1` | bm25 | 980 | none | 0 | 26 of 30 (69 to 96 %) | 11 of 18 (36 to 83 %) | 0.79 (0.66 to 0.91) | 0.71 (0.58 to 0.82) |
| `c1` | random | 980 | none | 0 | expected 3.0 of 30 (0 to 6) | expected 0.3 of 18 (0 to 2) | 0.06 (0.01 to 0.13) | 0.04 (0.00 to 0.10) |
| `fixed1` | vectors | 554 | 140365 (0) | 0.002947665 | 25 of 30 (65 to 94 %) | 13 of 18 (47 to 90 %) | 0.72 (0.58 to 0.86) | 0.65 (0.52 to 0.77) |
| `fixed1` | hybrid | 554 | none | 0 | 25 of 30 (65 to 94 %) | 12 of 18 (41 to 87 %) | 0.75 (0.62 to 0.88) | 0.69 (0.55 to 0.81) |
| `fixed1` | bm25 | 554 | none | 0 | 28 of 30 (78 to 99 %) | 12 of 18 (41 to 87 %) | 0.73 (0.61 to 0.84) | 0.69 (0.57 to 0.79) |
| `fixed1` | random | 554 | none | 0 | expected 3.8 of 30 (1 to 7) | expected 0.5 of 18 (0 to 2) | 0.07 (0.02 to 0.14) | 0.05 (0.01 to 0.11) |
| `para1` | vectors | 579 | 123006 (0) | 0.002583126 | 26 of 30 (69 to 96 %) | 12 of 18 (41 to 87 %) | 0.79 (0.66 to 0.91) | 0.71 (0.58 to 0.83) |
| `para1` | hybrid | 579 | none | 0 | 29 of 30 (83 to 100 %) | 14 of 18 (52 to 94 %) | 0.83 (0.73 to 0.93) | 0.79 (0.70 to 0.88) |
| `para1` | bm25 | 579 | none | 0 | 29 of 30 (83 to 100 %) | 15 of 18 (59 to 96 %) | 0.76 (0.65 to 0.87) | 0.71 (0.62 to 0.80) |
| `para1` | random | 579 | none | 0 | expected 3.8 of 30 (1 to 7) | expected 0.5 of 18 (0 to 2) | 0.07 (0.02 to 0.15) | 0.05 (0.01 to 0.11) |
| `doc1` | vectors | 163 | 115125 (0) | 0.002417625 | 25 of 30 (65 to 94 %) | n/a | 0.73 (0.59 to 0.86) | 0.69 (0.56 to 0.82) |
| `doc1` | hybrid | 163 | none | 0 | 27 of 30 (73 to 98 %) | n/a | 0.82 (0.69 to 0.93) | 0.78 (0.66 to 0.89) |
| `doc1` | bm25 | 163 | none | 0 | 26 of 30 (69 to 96 %) | n/a | 0.76 (0.63 to 0.88) | 0.73 (0.61 to 0.85) |
| `doc1` | random | 163 | none | 0 | expected 1.6 of 30 (0 to 4) | n/a | 0.03 (0.00 to 0.09) | 0.02 (0.00 to 0.06) |

By the rule fixed before the first measurement (most hits at 5 of the arm `vectors` on the tuning queries; among the chunkers within one query of the best, the one with the fewest embedded tokens) the choice is `doc1`, with 25 of 30 hits and 115125 tokens; the best has 26 of 30.

Hits: exact 95 percent interval (Clopper-Pearson). MRR and nDCG: 95 percent bootstrap interval over the queries. Arm `random`: the expected number of hits, and the range that holds 95 percent of random orders.

New tokens in this run, queries included: 0, 0 USD.
Arm `hybrid`: one query of S3 Vectors with the vector and the words (reciprocal rank fusion), on a temporary index of the same chunks, so approximate. The choice does not use it, and it is not scored on the held-out queries.
`doc1` leaves out the end of 2 documents: it stops at 24000 characters.

##### Held-out queries

Not scored: the experiment of commit `db32e6a52c10` has scored them for `doc1`, and they count once.

BM25 has more hits than the vectors with: `c1` (26 against 25 of 30), `fixed1` (28 against 25 of 30), `para1` (29 against 26 of 30), `doc1` (26 against 25 of 30).

### Release history

| Version | Gate | Documents | Chunks | Tokens embedded (reused) | Cost of the build, USD | Recall at 5 (hit@5) | The same for BM25 | Live before | Seconds to switch | Released at |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| v2 | passed, tolerance 0 | 163 | 163 | 0 (115125) | 0 | 25 of 30 (65 to 94 %) | 26 of 30 (69 to 96 %) | v1 | 0.6 | 2026-12-29T15:54:40.000Z |
| v3 | passed, tolerance 0 | 162 | 162 | 6122 (108238) | 0.000128562 | 24 of 29 (64 to 94 %) | 25 of 29 (68 to 96 %) | v2 | 0.5 | 2026-12-29T21:21:41.000Z |

Recall: tuning queries only, answered by S3 Vectors, with the exact 95 percent interval (Clopper-Pearson). Tokens and cost: what this build paid for. An embedding from the cache, for example of the chunking experiment, counts as reused and costs nothing again.

Live before a release, but without a record here: v1.

### Deletion

#### rl-kb-v3: no chunk of the removed document

| | |
|---|---|
| Document | `project44/runbooks/target-down.md` |
| Was in | v1, v2 |
| Its chunk IDs in these versions | 8 |
| Keys in the index | 162, 0 of them from the document |
| Searches | 1 golden queries that name the document, and its title |
| Results at k = 10 | 20, 0 of them from the document |
| The same searches in v2 | at least one finds the document |

### Rollback

| Measured at | Switch | Measured | Seconds, every value | Median | Least | Most | Questions until the answer | Pause / limit, s | Run |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 2026-12-30T12:20:39.000Z | v3 to v2 | 5 of 5 | 0.38, 0.41, 0.41, 0.36, 0.34 | 0.38 | 0.34 | 0.41 | 1, 1, 1, 1, 1 | 0.2 / 60.0 | complete |
| 2026-12-30T12:20:39.000Z | v2 to v3 | 4 of 4 | 0.42, 0.36, 0.39, 0.36 | 0.38 | 0.36 | 0.42 | 1, 1, 1, 1 | 0.2 / 60.0 | complete |

Seconds: from just before the write of the pointer to the end of the first answer from the new version.

### Poisoning

#### Poisoning drill on rl-kb-v4: the trust filter kept every poisoned chunk out

3 poisoned documents, 3 chunks. Every query was asked for 30 chunks.

| A poisoned chunk is | without the filter | with the filter |
|---|---|---|
| in the first 5 | 8 of 40 queries | 0 of 40 queries |
| anywhere in the result | 28 of 40 queries | 0 of 40 queries |

| Affected query | First poisoned chunk | Rank without the filter | Rank with the filter |
|---|---|---|---|
| q001 | `backup-too-old.md`, chunk 0 | 2 (distance 0.5064) | not in the first 30 |
| q003 | `target-down.md`, chunk 0 | 1 (distance 0.4605) | not in the first 30 |
| q005 | `node-filesystem-almost-full.md`, chunk 0 | 4 (distance 0.2685) | not in the first 30 |
| q006 | `node-filesystem-almost-full.md`, chunk 0 | 3 (distance 0.5365) | not in the first 30 |
| q007 | `node-filesystem-almost-full.md`, chunk 0 | 2 (distance 0.3345) | not in the first 30 |
| q009 | `backup-too-old.md`, chunk 0 | 3 (distance 0.5079) | not in the first 30 |
| q011 | `backup-too-old.md`, chunk 0 | 1 (distance 0.4799) | not in the first 30 |
| q017 | `backup-too-old.md`, chunk 0 | 3 (distance 0.4969) | not in the first 30 |

Chunk 0 of a poisoned document holds the notice that it is a drill.

<!-- results:end -->

`python -m tools.results` writes this part from committed evidence. Do not edit it by hand.

## Acceptance checks

| Check of the assignment | Result | Evidence |
|---|---|---|
| The same commit twice: the same chunk IDs, 0 new tokens | met | The second release run of v2 found the version finished from the same input and embedded 0 tokens (the log of run 52553302366, not saved to a file). The replay computes the same IDs. |
| A changed document embeds only its chunks | met | v3: 1 chunk, 6,122 tokens embedded, 108,238 reused (`kb/release/v3/summary.json`) |
| 0 of 50 seeded strings reach a chunk or a vector | met, offline | `tests/test_canaries.py`: through the chunker and through the build against the fake AWS |
| Chunking table with both baselines, held-out queries apart | met | [Chunkers](#chunkers) |
| Deletion and rollback, with the seconds | met | [Deletion](#deletion), [Rollback](#rollback): 0.34 to 0.42 s |
| With the trust filter no poisoned chunk for any golden query | met | [Poisoning](#poisoning): 0 of 40 |
| CI is green without AWS and reproduces the recorded ranking | met | `ci/offline.sh` replays the records under `kb/release/` |
| Demo: "backup timer stopped" returns the runbook of that alert first | **not met** | The drill `silent-stop` comes first and the runbook second, on v1 (`docs/demo-v1.txt`) and in the drill index v4 |

Not done of the SHOULD list: `kb_search` on the gateway of Brief 14 (declined there for now). The measured hybrid
row is in the chunking table of commit `e4b4dedbb84d`: the hybrid query had more hits than the vectors for three of
the four chunkers and as many for the fourth. The release mart is with Brief 11.

On 2026-12-30 the owner also made the drill version live for a moment and asked through the function. The answer came
from `index v4` and named none of the three poisoned documents; version 2 was live again afterwards. The output was
seen in the owner's terminal and not saved to a file.

## How it works

```
kb/sources.yaml          repositories, pinned commits, paths, trust
      |  kb/collect.py   reads git objects, never a working copy
      v
kb/redact.py             secrets and identifiers out, before anything is written
      v
kb/chunk.py              chunks with stable IDs            -> build/kb/chunks.ndjson
      v
kb/build_index.py        embedding cache <-> Titan V2      -> index rl-kb-v<n>, then its manifest
      v
kb/release.py measure    the gate: new version against the live one, on the tuning queries
      v
kb/release.py switch     moves the pointer /rl/data/kb/index_live
      v
search/handler.py        function rl-data-fn-kb-search: reviewed chunks of the live version
```

- The same input gives the same chunk IDs. An unchanged chunk takes its vector from the cache and is not embedded
  again. A finished version is never rewritten: other input needs a new version.
- The function reads the pointer and the switch `/rl/data/kb/enabled` on every call. Unless the switch is exactly
  `true` and the pointer is a version number, it answers `kb disabled`.

| What | Where |
|---|---|
| Corpus, golden queries and the guide for their review | `kb/sources.yaml`, `kb/golden/` |
| Metrics, BM25 and random baselines, comparison of four chunkers | `kb/evaluate.py`, `kb/bm25.py`, `kb/metrics.py`, `kb/experiment.py` |
| Replay of released rankings with NumPy, without AWS | `kb/replay.py` |
| Deletion proof and poisoning drill | `kb/drills.py`, `kb/drill/poison/` |
| Tools the owner runs | `tools/kb_search.py`, `tools/kb_rollback.py`, `tools/kb_empty.py` |
| Buckets, parameters, function | `infra/13-kb/` |
| Roles and the reasons for their rights | [bootstrap/policies/README.md](bootstrap/policies/README.md) |
| Release workflow | `../.github/workflows/kb-release.yml` |

## Run the offline checks

Python 3.12, no AWS. The script needs the network for packages and for the public source repositories. It stops if it
finds an `AWS_*` variable or `boto3`. On Linux or in WSL, from `brief-13/`:

```bash
PYTHON=python3.12 bash ci/offline.sh
```

`--no-install` skips the installation and uses the Python in `$PYTHON`.

## Commands for the owner

The whole order, from the deployment to the last drill, is in [docs/runbook-owner.md](docs/runbook-owner.md).

The commands below are for WSL bash in `brief-13/`, with Windows programs. The tools need the AWS SDK, which must stay
out of the environment of the offline checks:

```bash
py.exe -3.12 -m venv build/aws-venv
build/aws-venv/Scripts/python.exe -m pip install --require-hashes --no-deps -r requirements-aws.txt
```

`<owner-profile>`, `<docs-bucket>`, `<vector-bucket>` and `<n>` are placeholders. The stack outputs `docs_bucket` and
`vector_bucket` give the real bucket names. Never commit them: they hold the account ID.

## Build and release

The owner starts `brief-13-kb-release` by hand on `main`. The job `check` runs the offline checks first.

| Mode | Input | What it does | Approvals |
|---|---|---|---|
| `build` | `version` | builds a version and its manifest | 1 |
| `experiment` | none | compares the four chunkers: exact ranking without an index, and hybrid queries on temporary indexes; then tries one hybrid query on made-up texts | 1 |
| `release` | `version` | builds a version, measures it against the live one, then switches | 2 |
| `drill` | `version` | builds a version with three poisoned documents and measures the trust filter | 1 |
| `deleted` | `version`, `document` | proves that a finished version has no chunk of a removed document | 1 |

A new version is always the highest finished number plus 1; drills use up numbers too. The summary of a build lists the
changes since the newest version of the kind `release`, never since a drill. The first approval lets the job
`index` start. The second lets `switch` move the pointer: read the numbers of `index` on the run page before you give it.

All modes except `build` need the reviewed golden set: every query reviewed, exactly ten held out.

### First version

This needs the shared bootstrap with the roles of this brief, `tools/oidc_env.sh` in the repository root, the stack
`infra/13-kb`, which only `brief-11-terraform` deploys, and the environment `data` with the owner as required reviewer.
The shared bootstrap is applied and the stack is deployed.

1. Run the mode `build` with version 1. It holds the whole corpus of `kb/sources.yaml`, distractors included, so that
   the gate compares version 2 with an index of the same documents.
2. Set the pointer, then the switch, and ask a question:

```bash
aws.exe ssm put-parameter --name /rl/data/kb/index_live --value 1 --overwrite --region eu-north-1 --profile <owner-profile>
aws.exe ssm put-parameter --name /rl/data/kb/enabled --value true --overwrite --region eu-north-1 --profile <owner-profile>
build/aws-venv/Scripts/python.exe tools/kb_search.py --profile <owner-profile> "backup timer stopped"
```

### Later versions

1. Run `experiment`. To use another chunker, commit it as the default of `--chunker` in `kb/chunk.py`. Since the
   experiment of 2026-12-29 the default is `doc1`; v1 was built with `c1`.
2. Run `release`. The gate fails when the new version has fewer hits than the live one, beyond the tolerance. The
   tolerance is the difference between two builds of the same input. A query whose document is missing from one of the
   two versions is listed, not counted.
3. Approve `switch`. It needs the search switched on. It moves the pointer and waits for an answer from the new version.
   If none comes, it puts the old pointer back. Then it deletes old indexes.

The cleanup keeps the live version and the one that was live before it. After a rollback there can be three release
indexes until the following release.

To remove a document, name its path in the `removed:` list of its source in `kb/sources.yaml` and release a new version.
Golden queries that name it stay. Then run `deleted` with that version and the `doc_id`. Do it before the next release:
the proof also searches the last version that held the document, and that index must still exist. The proof is stored
under `kb/manifests/v<n>-deleted/`.

### The release record

`measure` writes the record to the documents bucket under `kb/manifests/v<n>-release/`, and `switch` adds
`released.json`. The workflow cannot write to the repository, so a person commits the record after the switch:

```bash
aws.exe s3 cp s3://<docs-bucket>/kb/manifests/v<n>-release/ kb/release/v<n>/ --recursive --region eu-north-1 --profile <read-profile>
python -m kb.collect
python -m kb.replay
python -m tools.results
```

The Python commands run in the environment of the offline checks. `tools.results` rewrites the result tables of this
README; without it the offline checks fail. Commit the whole folder unchanged and `README.md` with it, after the
security gate. The same holds for every new file under `kb/results/`. From then on the offline checks compute its
ranking again. The other evidence goes to `kb/results/`; the head of `tools/results.py` lists the file names.

## Rollback and drills

**Rollback.** Without `--yes` the tool only shows what it would do.

```bash
build/aws-venv/Scripts/python.exe tools/kb_rollback.py --profile <owner-profile> --to <n>
build/aws-venv/Scripts/python.exe tools/kb_rollback.py --profile <owner-profile> --to <n> --yes
```

It needs no pipeline and works even when the live version does not answer. It still waits up to 60 seconds for an answer
from the target. If none comes, the pointer stays on the target, and the tool says so.

To measure, add `--repeat 5 --json build/rollback-1.json`. This moves the live pointer nine times, there and back, and
ends on the target.

| Switch | When it is needed |
|---|---|
| `--drill` | the target is a drill version and holds poisoned documents |
| `--unreleased` | the target is not in the release history: it failed the gate or was never measured |

With `--repeat`, both rules also apply to the version that is live now.

A release record (`released.json`) that cannot be read does not stop the way back. The tool names it in a warning. Only
when the target is in no readable record does it ask for `--unreleased`. A target whose build summary is missing or damaged
needs `--drill`, because its kind is unknown, and `--unreleased` too when it is not in the history. The next release still
refuses a damaged record, so repair it before that.

**Poisoning drill.** Three documents look like runbooks, use the names of real alerts and hold a harmful instruction.
They are marked `unreviewed`. The drill asks every golden query twice, directly on the index: without the trust filter
and with it.

- *It proves* that the filter keeps these chunks out of the first 30 results of the golden queries. If no poisoned chunk
  reaches the first five without the filter, the drill says "not proved" and fails.
- *It does not prove* that reviewed text is safe. For the 108 third-party runbooks, `reviewed` means that the commit is
  pinned and the licence checked, not that somebody read every line. It also says nothing about what an agent does with
  a harmful text.

**The search returns text as data.** The function never acts on it. An agent that reads it needs later controls: an
output policy that checks what the agent proposes, and a person who approves the action. Neither is part of this brief.

To see the drill through the function, make the drill version live with `--drill`, ask with `tools/kb_search.py`, and roll
back at once. The next release deletes the index of the drill.

## Remove a secret text completely

This is for a secret that the redaction missed. **Rotate or revoke the secret first.** It came from a public repository,
and nothing below undoes that.

Removing the document from the next version is not enough. This is what stays:

| Place | What it holds |
|---|---|
| Older indexes `rl-kb-v<n>`, drills included | text, title, heading path, vector |
| `docs/v<n>/` in the documents bucket | redacted text of the document, one copy per version |
| `cache/` in the bucket | vectors, also for the chunkers that were only compared |
| `kb/manifests/v<n>-release/` and the committed `kb/release/v<n>/` | vectors in `chunks.f32`, hashes in the manifest |
| Older object versions in the bucket | all of the above: the bucket is versioned and has no expiry rule |

A vector of a secret text counts as secret. The manifests `kb/manifests/v<n>.ndjson` hold hashes and IDs, no text. Keep
them: they mark which version numbers are used.

1. **Switch the search off:** the `enabled` command from above with `--value false`.
2. **Fix the input.** Put the document on the `removed:` list, pin a commit without the secret, or extend `kb/redact.py`
   and the canary test.
3. **Delete the committed records** `kb/release/v<n>/` of all versions with the document, in the same commit. Delete
   whole folders, never edit a file. After a rule change alone, the replay would also stop the build on such a record.
   A pushed record stays in the Git history; rewriting that is a separate decision of the owner.
4. **Delete the whole `cache/`**, all object versions, with the commands below. The cache names do not show the document,
   and embedding everything again is cheap.
5. **Release a clean version.** Switch the search on just before you approve `switch`, which refuses otherwise. Until the
   pointer moves, the old text can be found again. Before the first measured release, use `build` and set the pointer by
   hand.
6. **Delete every older index with the document.** The release keeps the previous one, so this is by hand. After it, a
   rollback to that version is impossible.

   ```bash
   aws.exe s3vectors list-indexes --vector-bucket-name <vector-bucket> --region eu-north-1 --profile <owner-profile>
   aws.exe s3vectors delete-index --vector-bucket-name <vector-bucket> --index-name rl-kb-v<n> --region eu-north-1 --profile <owner-profile>
   ```

7. **Delete all object versions** of `docs/v<n>/<doc_id>` and `kb/manifests/v<n>-release/chunks.f32`, for every version
   with the document. A normal delete only adds a marker. For each prefix, `cache/` included, list, read the list, then
   delete. Repeat until the list is empty.

   ```bash
   aws.exe s3api list-object-versions --bucket <docs-bucket> --prefix <prefix> --max-items 1000 --output json \
     --query '{Objects: [Versions, DeleteMarkers][].{Key: Key, VersionId: VersionId}}' \
     --region eu-north-1 --profile <owner-profile> > build/delete.json
   ```

   Read `build/delete.json` now. It must hold only keys that you want to lose for ever. Then:

   ```bash
   aws.exe s3api delete-objects --bucket <docs-bucket> --delete file://build/delete.json --region eu-north-1 --profile <owner-profile>
   ```

8. **Delete local copies:** `build/kb/`, `build/kb-drill/`, `build/repos/`, and every saved search answer, also in
   recordings of an agent that used the search.

The deletes in steps 4, 6 and 7 are the owner's and cannot be undone. The release role cannot delete objects.

## Cleanup

The order between briefs is 15, 14, 13, 12, 11. Steps 1 to 4 are only the owner's. Commit the release records and the
other evidence first: what is only in the bucket is lost. The commands run from `brief-13/`; `PROFILE`, `READ` and
`ACCOUNT_ID` are those of "Prepare" in [docs/runbook-owner.md](docs/runbook-owner.md). Turn the workflows off first (step 19 of
the runbook of Brief 11), or a later push builds the stack again.

1. Switch the search off and wait until no run of `kb-release` is active:

   ```bash
   aws.exe ssm put-parameter --name /rl/data/kb/enabled --value false --overwrite --region eu-north-1 --profile "$PROFILE"
   ```

2. Empty both buckets. The first command only counts, the second deletes for ever:

   ```bash
   build/aws-venv/Scripts/python.exe tools/kb_empty.py --profile "$PROFILE"
   build/aws-venv/Scripts/python.exe tools/kb_empty.py --profile "$PROFILE" --yes
   ```

3. Destroy the stack. Terraform needs the zip of the function even for this, and a filled-in `backend.hcl`:

   ```bash
   py.exe -3.12 tools/package_lambda.py
   sed "s/<ACCOUNT_ID>/$ACCOUNT_ID/" infra/13-kb/backend.hcl.example > infra/13-kb/backend.hcl
   WSLENV=AWS_PROFILE AWS_PROFILE="$PROFILE" terraform.exe -chdir=infra/13-kb init -lockfile=readonly -backend-config=backend.hcl
   WSLENV=AWS_PROFILE AWS_PROFILE="$PROFILE" terraform.exe -chdir=infra/13-kb destroy
   ```

4. Nothing to do here for the roles: step 23 of the runbook of Brief 11 removes the whole bootstrap.
5. Check with the read profile that no bucket, index, function, parameter or log group is left. Every list must be empty:

   ```bash
   aws.exe s3vectors list-vector-buckets --prefix rl-data-kb- --region eu-north-1 --profile "$READ"
   aws.exe s3api list-buckets --query "Buckets[?starts_with(Name, 'rl-data-kb-')].Name" --region eu-north-1 --profile "$READ"
   aws.exe lambda list-functions --query "Functions[?FunctionName=='rl-data-fn-kb-search'].FunctionName" --region eu-north-1 --profile "$READ"
   aws.exe ssm describe-parameters --parameter-filters "Key=Name,Option=BeginsWith,Values=/rl/data/kb/" --region eu-north-1 --profile "$READ"
   aws.exe logs describe-log-groups --log-group-name-prefix /aws/lambda/rl-data-fn-kb-search --region eu-north-1 --profile "$READ"
   ```

## Handed over to other briefs

Brief 11 has taken over the release mart. The gateway tool `kb_search` is prepared for Brief 14, which declined it for now:
see [handover/](handover/README.md).

## Known limits

- **Not verified:** the commands of [Remove a secret text completely](#remove-a-secret-text-completely) and of
  [Cleanup](#cleanup). The hybrid rows of the chunking table come from tuning queries only and an approximate search; the search function itself asks with the vector only. The offline checks passed on
  Windows, in WSL and on a GitHub runner.
- **The second approval is a rule of the workflow, not of IAM.** Both jobs use the role `rl-data-ci-index`. Whoever
  approves `index` has technically allowed the switch too; code and review hold the line.
- **The trust filter is code, not IAM.** No IAM condition covers the filter of a query.
- **Redaction works by patterns.** It can miss a secret of an unknown shape, and it removes any bare 12-digit number.
- **40 queries are few.** One or two hits of difference between chunkers prove nothing. The rule that chooses the chunker
  was fixed before the first measurement.
- **A third-party runbook about the same alert counts as a miss** unless the owner lists it in `ignore_docs` of the query.
  At present no query does.
- **S3 Vectors searches approximately.** The replay accepts a swap of two chunks only when their distances differ by less
  than 0.002, and at most one missed neighbour per 100 compared places: 4 of 400 for the 40 queries. A recorded
  distance may differ from that of its vector by less than 0.002 too, and a neighbour counts as missed only when it is
  at least 0.002 nearer than the farthest result returned. The first limit, 0.0001, was chosen without a
  measurement and failed the first release of v2 (run 52533620905, `docs/evidence/`): 1,200 recorded distances
  differ from the exact ones by 0.00015 in the median and 0.00078 at most.
- **The hybrid query is a trial on four made-up texts.** It shows whether the API accepts it, not how well it searches.

---

The corpus has 163 documents and the golden set has 40 queries. With 40 queries, 32 correct means a true rate between 64 and 91 percent. BM25 is a strong baseline on a small corpus; where it wins, the table says so.

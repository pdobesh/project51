# ADR 0003: An own index pipeline on S3 Vectors, released from GitHub Actions

Date: 2026-12-23. Status: **accepted** by the owner on 2026-12-23, in the chat of the session of Brief 13.
Amended on 2026-12-23 with the owner's word: the mode `deleted` of the job `index`.

By the rule in `docs/lab-settings.md`, only a job that an accepted ADR names may ask for an ID token: here the
two jobs of `kb-release.yml` named below.

The measured parts were filled in on 2026-12-30 (section Evidence).

## Context

The lab's runbooks, postmortems, decision records and READMEs become a vector index that a triage agent
can search. A wrong index is as harmful as a wrong runbook, so the index is treated like data in a
pipeline: built from pinned inputs, measured, released, and rolled back in seconds.

Facts this decision rests on (checked in the AWS documentation on 2026-12-23):

- An index of S3 Vectors cannot be changed after it is created: dimension, distance metric and the list
  of non-filterable metadata keys are fixed.
- In the Terraform provider every argument of an index forces its replacement.
- A vector bucket can be deleted only when it holds no index.
- `QueryVectors` with a metadata filter, or with returned metadata, also needs `GetVectors`.
- The embedding model is Titan Text Embeddings V2, called in `eu-north-1` itself.

## Decision

1. **The pipeline calls S3 Vectors and the embedding model directly.** No managed knowledge base. The brief
   has to show that the same input gives the same chunks, that unchanged text is not embedded twice, and
   why a query found what it found. That needs the chunk IDs, the embedding cache, the token counts and the
   manifest in our hands.
2. **An index version is data, not a Terraform resource.** Terraform owns the vector bucket, the documents
   bucket, the two parameters and the function. The build job creates `rl-kb-v<n>` through the API and
   never changes a version that has a manifest. If versions were resources, a new version would be a pull
   request with a plan that destroys an index, and a rollback would need an apply.
3. **A release is one write to `/rl/data/kb/index_live`.** A rollback is the same write with the older
   number. The function reads the parameter on every call. The live version and the one released before it
   are never deleted.
4. **The switch belongs to the owner.** `/rl/data/kb/enabled` has to be exactly `true`; anything else, or a
   parameter that cannot be read, means `kb disabled`. The release role has no right on it.
5. **512 dimensions, the same for every version.** The function embeds the query with one fixed dimension,
   so a pointer can go back to any version. 1,024 dimensions were not compared, in quality or in cost. The cost of 512 by
   calculation: 980 chunks of 512 numbers of 4 bytes are about 2 MB of vectors, about 0.0001 USD a month at 0.06 USD per GB
   (vector data only). Titan bills the input tokens, so the dimension does not change the cost of embedding.
6. **The trust filter is code, not IAM.** IAM can limit which index a role queries, not which filter it
   sends. The function always filters on `trust = "reviewed"`, refuses unknown input keys, and gives an
   error instead of results if a chunk with another value ever comes back.

### Jobs with access to AWS

GitHub stores no AWS credential. Two jobs, both in `.github/workflows/kb-release.yml`, may set
`id-token: write`. No other job of this brief may.

| Job | Runs in mode | What it does in AWS | Approval |
|---|---|---|---|
| `index` | `build`, `experiment`, `release`, `drill`, `deleted` | embeds, creates and measures `rl-kb-*` indexes, writes documents, cache and manifests; in `deleted` it only embeds and searches, and writes the proof and the cache | environment `data`, before the job starts |
| `switch` | `release` | writes the live pointer, calls the search function once, deletes retired indexes | environment `data`, a second approval, with the numbers of `index` in the run summary |

- `deleted` proves that a finished version holds no chunk of a removed document. It creates and deletes no index,
  and stores its result under `kb/manifests/v<n>-deleted/`. It needs no right that the role does not have already.
- Both assume `rl-data-ci-index` with `tools/oidc_env.sh`. A session lasts at most one hour.
- The trust is one statement with `StringEquals` only: audience, the subject with numeric IDs and
  `environment:data`, `job_workflow_ref` = `kb-release.yml` at `refs/heads/main`, and `ref`. Every workflow
  of the environment `data` has the same subject, so the file is what keeps this role to this workflow.
- `kb-release.yml` starts by hand only and must never get `workflow_call`: as a reusable workflow it would
  lend its `job_workflow_ref`, and so the role, to its caller. The workflow comes with a test for both
  (phase 4).
- The one secret is `ACCOUNT_ID`, an identifier.
- What the role may do is in `bootstrap/policies/README.md`. It cannot change IAM, switch the search on or
  off, delete an object, or touch an index that is not named `rl-kb-*`.

## Consequences

- We maintain a chunker, a cache, a build and a gate that a managed service would bring along. In return
  every step can be replayed offline, without AWS, in the required check.
- Terraform does not see index versions. They do not show up as drift, and `terraform destroy` fails until
  the owner empties the vector bucket with `tools/kb_empty.py` (phase 7).
- Two approvals per release. The environment asks for one per job, and the role needs the environment, so
  the first one cannot be left out.
- A deleted document leaves the next version of the index. It stays in the older version, in the embedding
  cache and in the history of the bucket. The README describes the complete removal of a text.
- The drill role is the release role: the measurement without the trust filter needs a query that the
  function refuses to send. Whoever can approve `kb-release.yml` can therefore read unreviewed chunks.

## What would change the decision

- **A reranker.** Amazon Bedrock has none in `eu-north-1`; the nearest Region with one is `eu-central-1`
  (AWS documentation, 2026-12-23), and the lab stays in one Region. With one, the search would fetch more than
  ten chunks and let the reranker choose, and the comparison of chunkers would have to be repeated.
- **A corpus that changes every hour.** Building a whole new version per change would then cost more than
  updating one index in place, and the release step would need another shape.
- **Hybrid search.** Measured on 2026-12-31 (`kb/results/experiment-e4b4dedbb84d.json`): with the vector
  and the words in one query, hits at 5 on the 30 tuning queries were 28 (`c1`, vectors 25), 25 (`fixed1`,
  25), 29 (`para1`, 26) and 27 (`doc1`, 25). The intervals overlap, and it was not scored on the held-out
  queries. The released index and the search function stay vector-only. Changing that would need indexes
  with a searchable text field, a new query in the function and in the gate, and a replay that no longer
  can rank by NumPy alone.

## Evidence

Measured in AWS on 2026-12-29 and 2026-12-30. The tables are in the [README](../../README.md#results).
Tuning queries (30) unless said otherwise.

- **Chunkers** (`kb/results/experiment-db32e6a52c10.json`): hits at 5 of the vectors were 25 (`c1`),
  25 (`fixed1`), 26 (`para1`) and 25 (`doc1`). By the rule fixed beforehand `doc1` is released: within one
  query of the best with the fewest embedded tokens. It cuts two documents at 24,000 characters. BM25 had
  more hits than the vectors for every chunker.
- **Tolerance of the gate:** two builds of the same input differed by 0 hits, so the gate forgives nothing.
- **Tolerance of the replay:** recorded and exact distances differ by 0.00078 at most. The limit is 0.002.
  The first limit, 0.0001, was chosen without a measurement and failed the first release of v2
  (`docs/evidence/`).
- **Incremental build:** release v3 embedded 1 chunk (6,122 tokens) and reused 108,238 tokens.
- **Rollback:** 5 switches to v2 took 0.34 to 0.41 s and 4 switches back 0.36 to 0.42 s, from the write of
  the pointer to the first answer (`kb/results/rollback-1.json`).
- **Deletion:** `project44/runbooks/target-down.md` has no key and no search result in v3; the same searches
  find it in v2 (`kb/results/deleted-v3.json`).
- **Poisoned chunks** (`kb/results/poison-v4.json`): without the filter one was in the first five for 8 of
  40 queries and in the first 30 for 28 of 40. With the filter for 0 of 40.

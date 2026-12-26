# Role policies of Brief 13

JSON has no comments, so the reasons live here. Brief 11 owns the one bootstrap for all roles under
`/rl/data/` (`brief-11/PLAN.md`, 10.3 and 10.4). This folder is what Brief 13 hands to it:

| File | What it is |
|---|---|
| `<role>.json.tftpl` + `../roles.yaml` | a role of this brief: its policy, its description, who may assume it |
| `<role>.brief-13.json.tftpl` | a fragment: Allow statements this brief adds to a role of Brief 11 |

The render for account `111122223333` is in `../tests/golden/`. `python -m bootstrap.render --write`
rewrites it, `--check` compares, `--sizes` prints the size of each policy. A golden file is the reviewed
statement of what a role may do.

Placeholders used: `${partition}`, `${region}`, `${account_id}`, and two that Brief 11 added for this
brief: `${kb_vector_bucket}` and `${kb_docs_bucket}`. The model ID is written out: it is public, and one
fixed model is part of the design.

## The roles of this brief

| Role | May | Must not, and why | Assumed by |
|---|---|---|---|
| `rl-data-ci-index` | call the one embedding model; create, fill, query and delete indexes `rl-kb-*`; read the documents bucket and write under `docs/`, `cache/` and `kb/manifests/`; read and write the live pointer; call the search function | Write `/rl/data/kb/enabled`: switching the search on is the owner's decision. Delete an object: the bucket's history is evidence. | jobs of `kb-release.yml` on `main` in the environment `data` |
| `rl-data-fn-kb-search` | read the switch and the pointer; call the same model; query indexes `rl-kb-v*`; write its own log | Write anything. Reach the temporary indexes `rl-kb-x-*`, which hold unreviewed measurements. | Lambda |

Three points that IAM does not show:

- **`s3vectors:GetVectors` in the search role** is not for reading vectors one by one. AWS requires it for a
  query with a filter or with returned metadata, and every query of the function has both.
- **The trust filter cannot be put into IAM.** No condition key covers the filter of a query. The control is
  the code of the function (`search/handler.py`) and its tests.
- **`s3vectors:TagResource` in the build role** is needed because the indexes are created with the lab's three
  tags.

`rl-data-ci-index` differs from the text of the brief in two places, both approved in PLAN.md: it may write
`docs/` and `cache/` besides the manifests (D1), and it may create and delete indexes besides writing vectors
(D2).

**Both jobs of `kb-release.yml` use this one role, so the second approval is a rule of the workflow, not of IAM.**
Whoever approves the job `index` has already allowed everything in the table: with other code in that job, the
role could move the pointer, or change or delete the live index. IAM cannot protect the live version, because its
name changes with every release. What holds are the code (`kb/build_index.py` never deletes or rewrites the live
version, with tests), the review of `main`, and the trust policy, which accepts only `kb-release.yml` on `main`.

## The fragments

| Fragment | Adds | Not in it, on purpose |
|---|---|---|
| `rl-data-ci-apply.brief-13` | create and change what `infra/13-kb` manages: the vector bucket, the documents bucket, the function, its log group, the two parameters | A direct right on vectors or objects. Deleting the two buckets or the two parameters: a pipeline never needs it, and the owner's cleanup does it with the owner's identity. Any IAM action. |
| `rl-data-ci-plan.brief-13` | the reads of the same resources, for `terraform plan` | Any write. Every read here is also in the apply fragment, because an apply refreshes first. |

- **Indirectly the apply fragment reaches further.** `s3:PutBucketPolicy` and `s3:PutBucketPublicAccessBlock` could
  open the documents bucket, and `lambda:UpdateFunctionCode` runs code with the search role. Terraform cannot
  manage the stack without the three. The controls are the owner's approval of every plan and, for a public
  bucket, a Deny or an account-wide public access block, which was asked of the shared bootstrap (below).
- `s3:TagResource` stands next to `s3:PutBucketTagging`: provider 6.75.0 creates a bucket with its tags in one
  call, which needs the first; it uses the second for a later change.
- The bucket reads are the list that Brief 10 uses for its plan role. The provider reads all of these settings
  for every bucket, also those the stack does not set.
- `s3:CreateBucket` is the one S3 statement without `s3:ResourceAccount`: the bucket does not exist yet, and a
  new bucket is always the caller's own.
- `"Resource": "*"` appears for `ssm:DescribeParameters` only, which takes nothing narrower, and requires the
  Region.
- `ssm:PutParameter` lets an approved apply change the value of the switch. Terraform needs the action to create
  the parameter; `ignore_changes` keeps it from ever changing the value.

These rights are derived from the documentation and the provider's source. No apply has run yet, so a missing
action can still show up in the first one.

## What the shared bootstrap has to provide

Brief 11 has the two roles and the fragments since commit `500e83d`. The list is what was asked for.

1. **`iam:PassRole`** for `rl-data-ci-apply` on `role/rl/data/rl-data-fn-kb-search` to `lambda.amazonaws.com`.
2. **The Deny guardrails** must let through what the fragments allow: S3 Vectors on the one bucket, the
   documents bucket, the function, the parameters under `/rl/data/kb/` and the function's log group.
   They should also deny a public bucket policy, or the account-wide S3 public access block should be on.
3. **The trust key `github`** in `roles.yaml`, for `rl-data-ci-index`. The comment in that file says how it
   becomes a trust policy, and `../tests/golden/rl-data-ci-index.json` shows the result.
4. **State:** the key `project51/brief-13/13-kb/terraform.tfstate` and its lock file for both CI roles.
5. **The preparation step** of the stack, before plan and before apply, without AWS access:
   `python tools/package_lambda.py` in `brief-13/`. It needs only Python 3.12 and gives the same bytes on
   every machine.

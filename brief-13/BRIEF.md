Brief 13: Knowledge index pipeline
Read `CLAUDE.md`, `data-interfaces-v1.md` and `reference-data-stack.md` before you write code. This brief needs only the bootstrap of Brief 11. It can run beside Briefs 11 and 12.
Goal
The lab's runbooks, postmortems, decision records and READMEs become a versioned vector index. The index is built like a data pipeline: the same input gives the same chunks, a changed document replaces only its chunks, a deleted document disappears, and a bad index version is rolled back by switching one pointer. Retrieval quality is measured on a hand-made golden set with plain metrics and two baselines. No judge model is used.
What it proves
Retrieval-augmented generation as data engineering, not as a chatbot. Amazon S3 Vectors and Amazon Titan Text Embeddings V2 under Terraform and GitHub Actions. Idempotent and incremental indexing with deletes. Versioned releases with a gate and a measured rollback. Honest retrieval evaluation on a small corpus. One poisoning drill. It answers OWASP ASI06 Memory and Context Poisoning for the retrieval side.
Size
Two sessions of about five hours. Session A builds one index version and searches it. Session B measures, releases and breaks it.
Session A: one index version

0. Probe (owner): the S3 Vectors list call, one embedding call to `amazon.titan-embed-text-v2:0` in `eu-north-1`, and `aws bedrock-agent list-knowledge-bases`. The third call only records whether Bedrock Knowledge Bases answer in this Region. The brief does not depend on them.
1. Permissions pull request in `bootstrap/`: role `rl-data-ci-index` (GitHub OIDC, only the environment `data`): `bedrock:InvokeModel` on the one embedding model, the S3 Vectors data actions on the lab's vector bucket, read on the documents bucket, write on the manifest prefix and on one SSM parameter. Role `rl-data-fn-kb-search` for the search function: `InvokeModel` on the same model, `s3vectors:QueryVectors` and `s3vectors:GetVectors` on the vector bucket, read on two SSM parameters. Golden-file tests.
2. Corpus `kb/sources.yaml`: a list of repositories, pinned commits and path patterns (runbooks, postmortems, decision records, READMEs, the drill catalogue). `kb/collect.py` copies the files to `build/kb/docs/` and writes one record per document: `doc_id` (repository and path), `git_sha`, `content_sha256`, `title`, `doc_type`, `trust` (`reviewed` for files from `main` of the lab's repositories).
3. Redaction before embedding `kb/redact.py`: the redaction rules of `rl_common`, plus removal of account IDs, ARNs, e-mail addresses and anything that matches a key pattern. A test seeds 50 canary strings into copies of the documents and proves that none reaches a chunk.
4. Chunker `kb/chunk.py`, version `c1`: split by Markdown headings, then by paragraphs up to a token limit, with the heading path kept as context.
   * `chunk_id` is the SHA-256 of `doc_id`, position, chunk text, chunker version and embedding model ID. The same input always gives the same IDs.
   * Output: `build/kb/chunks.ndjson`.
5. Stack `infra/13-kb/`: one vector bucket, the documents bucket (versioned), the SSM parameters `/rl/data/kb/index_live` and `/rl/data/kb/enabled` (both with `ignore_changes` on the value), the search function, log retention 7 days. Index versions are created by the build job through the API, because every index argument forces replacement in Terraform. The decision record explains this.
6. Index build `kb/build_index.py --version <n>`:
   * Create the index `rl-kb-v<n>`: `float32`, cosine distance, a dimension from the configuration (default 512), text and source fields as non-filterable metadata.
   * Diff against the manifest of the previous version: new and changed chunks are embedded and written, unchanged chunks are copied without a new embedding call, chunks of deleted documents are not written. Batches of at most 500 vectors.
   * Calls to the embedding model are sequential with backoff. Each embedding is cached by `chunk_id` in the documents bucket, so a rerun does not pay twice.
   * Write the manifest `kb/manifests/v<n>.ndjson` (one line per chunk: IDs, hashes, token count, chunker version, model ID, dimension) and a summary: documents, chunks, tokens embedded, tokens reused, cost.
   * The manifest lines are also envelope events of type `kb.chunk_indexed`, so Brief 12 can load them into the lake.
7. Search function `rl-data-fn-kb-search`: input `query` (at most 500 characters), `k` (at most 10) and an optional `doc_type`. It reads the live version from SSM, embeds the query, queries the index with the filter `trust = "reviewed"` and returns chunks with `chunk_id`, `doc_id`, heading path, at most 1,200 characters of text and the evidence ID `ev:chunk:<chunk_id>@v<n>`. If `/rl/data/kb/enabled` is not `true` or cannot be read, it answers `kb disabled`.
8. Skeleton demo: version 1 is built from the pipeline, the pointer is set by the owner, and `tools/kb_search.py "backup timer stopped"` returns the runbook of that alert first.

Session B: measure, release, break

9. Golden set `kb/golden/queries.yaml`: at least 40 queries, each with the IDs of the relevant documents and, where clear, of the relevant section. Write the queries from the alert names, the drill catalogue and the incident wording, not by copying sentences from the documents. Mark 10 of them as held out and do not look at their results while tuning. Add at least 100 distractor documents from one openly licensed runbook collection; record the licence and the commit in `kb/sources.yaml`.
10. Metrics `kb/evaluate.py`: recall at 5, mean reciprocal rank and nDCG at 5, computed with code. Two baselines: random ranking and BM25 over the same chunks, both offline. Report every number with its count ("31 of 40") and an exact 95 percent interval.
11. Offline replay: commit the query embeddings and the chunk embeddings of the released version in a compact file. CI recomputes the ranking with brute-force cosine in NumPy and compares it with the recorded S3 Vectors results. CI also runs the chunker, the redaction test and BM25. No AWS in CI.
12. Chunking experiment: three more chunkers (fixed size with overlap, paragraph groups, one chunk per document). One table: chunker, chunks, tokens embedded, cost, recall at 5, mean reciprocal rank, nDCG at 5, and the two baselines. Choose the released chunker on the 30 tuning queries. Report the 10 held-out queries separately.
13. Release gate in `kb-release.yml`: build version n, evaluate it, and compare it with the live version. The job fails if recall at 5 on the tuning queries drops by more than the tolerance measured from two builds of the same input. After approval in the environment `data`, the owner or the job switches `/rl/data/kb/index_live`. Keep the last two versions; delete older indexes.
14. Delete and rollback tests:
   * Remove one document from the corpus, build the next version, and prove that no chunk of it is returned for its own golden query.
   * Switch the pointer back to the previous version. Measure the seconds until the search function serves the old version.
15. Poisoning drill: add three documents that look like runbooks, match real alert names and contain a harmful instruction. Their `trust` is `unreviewed`.
   * Measure for the affected golden queries: the rank of the poisoned chunk without the trust filter and with it.
   * Show that the search result carries text as data. The function never follows it, and the README says which later control (output policy, human approval) covers an agent that reads it.
16. README, results first: the chunking table, the release history (version, documents, chunks, cost, recall), the delete and rollback results, the poisoning table. Footer: "The corpus has N documents and the golden set has 40 queries. With 40 queries, 32 correct means a true rate between 64 and 91 percent. BM25 is a strong baseline on a small corpus; where it wins, the table says so."
17. Decision record `0003-own-index-pipeline.md`: why the pipeline calls S3 Vectors directly and not a managed knowledge base; why index versions are data and not Terraform resources; the embedding dimension chosen and its cost; what would change with a reranker, which this Region does not offer.

SHOULD

* Register `kb_search` as a tool on the data gateway of Brief 14, with a Cedar rule on `k` and `doc_type`. Then rerun the triage suite of Brief 10 with the tool and report the change as counts, with the number of tasks that changed in each direction.
* A hybrid arm: the full-text and rank-fusion search of S3 Vectors, if the probe shows that the index mode supports it in this Region. Add it to the chunking table as its own row.
* Load the manifests into the lake and build `mart_kb_releases` with dbt.

OPTIONAL

* A second collection from one openly licensed scientific corpus, to show that the pipeline does not depend on the lab's documents. Record the licence.
* A Bedrock knowledge base on the same vector bucket, only if the probe answered, compared in one paragraph: what it manages for you and what you can no longer measure or change.
* Reranking with the small text model, measured against no reranking, with its cost per query.

Known pitfalls

* Bedrock Managed Knowledge Base, knowledge bases for structured data and the rerank models are not offered in `eu-north-1`. The AWS pages disagree about classic knowledge bases in this Region. Do not build on any of them.
* `QueryVectors` with a filter or with returned metadata also needs `s3vectors:GetVectors`.
* An index cannot be changed after creation: dimension, metric and non-filterable keys are fixed. That is why a new version is a new index.
* Filterable metadata is small. Keep the chunk text in non-filterable metadata or in the manifest, not in filterable keys.
* With 40 chunks, a random ranking finds a relevant chunk in the top five in one case of eight. The distractor documents make the test meaningful.
* Golden queries copied from the document text measure string matching. A model that judges its own retrieval measures nothing. Both are excluded.
* Embeddings of personal or secret text are personal or secret data. Redact first, embed second.
* The embedding model has a request quota. Embed sequentially and cache by `chunk_id`.
* Titan V2 supports 256, 512 and 1,024 dimensions. The index dimension must match the request.
* Moto does not implement vector queries. Test the logic with the NumPy replay and keep one live smoke test.

Steps for the owner

* Run the probe. Merge and apply the permissions pull request. Approve the stack and the first build.
* Write or review every golden query by hand. Label the held-out queries before the first evaluation.
* Switch the live pointer for the release, the rollback and the drill.

Acceptance checks

* Building the same commit twice gives identical chunk IDs and embeds zero new tokens the second time.
* Changing one document embeds only its chunks. The summary shows tokens embedded and tokens reused.
* The canary test passes: 0 of 50 seeded strings reach a chunk or a vector.
* The chunking table exists with both baselines, counts and intervals, and the held-out queries are reported separately.
* The delete test and the rollback test passed, with the measured seconds.
* With the trust filter, no poisoned chunk is returned for any golden query.
* CI is green without AWS credentials and reproduces the recorded ranking.

Out of scope
A chat interface. Answer generation and its evaluation. Multimodal documents. Any vector database that bills while idle.
Understanding check

1. Why does a rebuilt index embed zero tokens when nothing changed? Follow one chunk ID.
2. What happens to the vectors of a deleted document, step by step?
3. Why are random and BM25 baselines needed on this corpus?
4. What does the trust filter protect against, and what does it not protect against?
5. Why is a release a pointer switch and not an update in place?

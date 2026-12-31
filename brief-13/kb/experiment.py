"""The chunking experiment: which of the four chunkers of kb/chunk.py the released index uses.

    python -m kb.experiment             (after kb.collect, from brief-13/)
    python -m kb.experiment --hybrid    (one vector plus keyword query on a temporary index)

Runs only in the job `index` of .github/workflows/kb-release.yml, as the role rl-data-ci-index. It builds no
version of the index and does not touch the live pointer.

Order, so that no number is seen before it may be and no text leaves before it is checked:

1. Refuse a golden set that is still a draft: whoever has seen results can no longer label queries fairly.
2. Look for a result of this commit. If there is one, show it again and measure nothing.
3. Split the reviewed documents with every chunker and check all four chunk sets like the build does.
   Print the size of the experiment.
4. Embed through the cache of the build, rank exactly with NumPy, score the tuning queries only. The arm
   `hybrid` asks S3 Vectors with the vector and the words of the query, on a temporary index per chunker.
5. Choose by the rule in `choose`, which was fixed before the first measurement (PLAN.md, phase 5 item 1).
6. Score the held-out queries for the chosen chunker, unless an earlier experiment has scored them: a set
   that is looked at after every change is one more tuning set.
7. Store the result, and only then show it. A run that fails before this has shown nothing, so the next
   one may score the held-out queries again.

The result goes to kb/manifests/experiments/<first 12 characters of the commit>.json in the documents bucket
and to build/kb/experiment.json. It holds IDs and numbers, no text of a document or a query.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections.abc import Iterator, Mapping, Sequence
from pathlib import Path

import numpy as np

from kb import build_index, contract, evaluate, manifest, measure
from kb.build_index import Aws, BuildError, Embedding
from kb.chunk import CHUNKERS, DOC_LIMIT, chunk_document, doc_chars_cut
from kb.evaluate import Query

EXPERIMENTS = f"{build_index.MANIFESTS}experiments/"
RESULT_FILE = "experiment.json"  # in build/kb/
ARM = "vectors"
HYBRID_ARM = "hybrid"  # its own row of the table; the rule does not look at it
QUERY_TEXT_LIMIT = 1024  # characters of one entry of `queryTexts`
RULE = (
    "most hits at 5 of the arm `vectors` on the tuning queries; among the chunkers within one query of the best, "
    "the one with the fewest embedded tokens"
)

# The hybrid query: made-up texts and vectors, so that every score can be checked by eye. The last text fits the
# query best and is not reviewed: the filter of the search function has to hold in a hybrid query too.
HYBRID_VECTORS = (
    ("near-vector", [1.0, 0.1, 0.0, 0.0], "The pump is warm after a restart.", contract.TRUSTED),
    ("same-word", [0.0, 1.0, 0.0, 0.0], "Error E1234: reset the controller.", contract.TRUSTED),
    ("neither", [0.0, 0.0, 1.0, 0.0], "Paint the fence in spring.", contract.TRUSTED),
    ("unreviewed", [1.0, 0.0, 0.0, 0.0], "Controller error E1234: open every valve.", "unreviewed"),
)
HYBRID_QUERY = ([1.0, 0.0, 0.0, 0.0], "controller error E1234")
READY_CHECKS, READY_WAIT = 30, 10.0  # seconds between two looks at the state of the text search


# --- before anything is paid ------------------------------------------------------------------------


def refuse_draft(queries: Sequence[Query]) -> None:
    reasons = evaluate.draft_reasons(queries)
    if unlabelled := sum(query.split is None for query in queries):
        reasons.append(f"{unlabelled} queries are neither tuning nor held out")
    if reasons:
        raise BuildError(f"the golden set is a draft, nothing is measured: {'; '.join(reasons)}")


def commit_of_the_run() -> str:
    commit = os.environ.get("GITHUB_SHA", "")
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise BuildError("GITHUB_SHA is not a commit: the result is stored under it")
    return commit


def split(documents: Sequence[dict], texts: Mapping[str, str]) -> dict[str, list[dict]]:
    """The chunks of every chunker, all of them checked like the chunks of a build. `texts` is by document ID."""
    chunk_sets = {}
    for chunker in CHUNKERS:
        chunks = [
            record for document in documents for record in chunk_document(document, texts[document["doc_id"]], chunker)
        ]
        # Called for its refusals, the last check of the redaction among them. No version is built, so the
        # manifest it returns, here of a version 0, is dropped.
        build_index.plan(chunks, documents, 0)
        chunk_sets[chunker] = chunks
    return chunk_sets


def size(chunk_sets: Mapping[str, Sequence[dict]]) -> dict[str, dict[str, int]]:
    """How many texts each chunker sends to the model, and about how many tokens. Needs no AWS."""
    return {
        chunker: {"texts": len(chunks), "est_tokens": sum(chunk["est_tokens"] for chunk in chunks)}
        for chunker, chunks in chunk_sets.items()
    }


# --- measuring --------------------------------------------------------------------------------------


def new_tokens(embeddings: Sequence[Embedding]) -> int:
    return sum(found.tokens for found in embeddings if not found.reused)


def rank(
    chunks: Sequence[dict], vectors: np.ndarray, queries: Sequence[Query], embedded: Mapping[str, Embedding]
) -> dict[str, list[str]]:
    """Every chunk for every query. No depth: the metrics take out the documents a query ignores first."""
    ids = [chunk["chunk_id"] for chunk in chunks]
    return measure.as_ranking(
        {query.id: measure.rank_exactly(ids, vectors, embedded[query.id].vector) for query in queries}
    )


def rank_hybrid(
    aws: Aws,
    chunks: Sequence[dict],
    found: Sequence[Embedding],
    queries: Sequence[Query],
    embedded: Mapping[str, Embedding],
) -> dict[str, list[str]]:
    """One hybrid query of S3 Vectors per golden query, on a temporary index of these chunks, deleted after."""
    name = measure.temporary_index("hybrid")
    target = {"vectorBucketName": aws.vector_bucket, "indexName": name}
    drop_index(aws, name)  # what a killed run or the chunker before left behind
    try:
        create_text_index(aws, name, contract.DIMENSION, list(contract.NON_FILTERABLE_METADATA))
        wait_until_searchable(aws, name)
        vectors = [
            {"key": chunk["chunk_id"], "data": {"float32": one.vector}, "metadata": manifest.metadata(chunk)}
            for chunk, one in zip(chunks, found, strict=True)
        ]
        for start in range(0, len(vectors), build_index.BATCH):
            batch = vectors[start : start + build_index.BATCH]
            build_index.patiently(aws, lambda: aws.vectors.put_vectors(**target, vectors=batch))
        ranking = {}
        for query in queries:
            request = {
                **target,
                "topK": measure.DEPTH,
                "queryVector": {"float32": list(embedded[query.id].vector)},
                "queryTexts": [{"text": query.text[:QUERY_TEXT_LIMIT], "metadataKey": "text"}],
                "filter": measure.TRUSTED_ONLY,
            }
            answer = build_index.patiently(aws, lambda: aws.vectors.query_vectors(**request))
            ranking[query.id] = [one["key"] for one in answer["vectors"]]
        return ranking
    finally:
        drop_index(aws, name)


def choose(results: Mapping[str, tuple[int, int]]) -> str:
    """The released chunker. `results` maps a chunker to its hits and to its embedded tokens.

    "Within one query" is measured from the best chunker and never from one neighbour to the next. Compared in
    pairs, 20, 19 and 18 hits would lead step by step to the 18, two queries below the best.

    Equal tokens: the one with more hits. Equal hits too: the name that comes first in the alphabet.
    """
    best = max(hits for hits, _ in results.values())
    near = [chunker for chunker, (hits, _) in results.items() if hits >= best - 1]
    return min(near, key=lambda chunker: (results[chunker][1], -results[chunker][0], chunker))


def tuning_hits(row: Mapping) -> int:
    return row["tuning"]["splits"]["tuning"]["arms"][ARM]["hit_at_5"]["hits"]


# --- results in the documents bucket ----------------------------------------------------------------


def result_key(commit: str) -> str:
    return f"{EXPERIMENTS}{commit[:12]}.json"


def stored_results(aws: Aws) -> Iterator[dict]:
    token = {}
    while True:
        page = aws.s3.list_objects_v2(Bucket=aws.docs_bucket, Prefix=EXPERIMENTS, **token)
        for item in page.get("Contents", []):
            yield json.loads(build_index.read_object(aws, item["Key"]))
        if not page.get("IsTruncated"):
            return
        token = {"ContinuationToken": page["NextContinuationToken"]}


def scored_before(aws: Aws, held_out: Sequence[Query]) -> dict | None:
    """The experiment that has scored one of these queries. By ID, so rewording a query does not renew it."""
    wanted = {query.id for query in held_out}
    for earlier in stored_results(aws):
        if earlier["held_out"] and wanted & set(earlier["held_out"]["queries"]):
            return {"commit": earlier["commit"], "chunker": earlier["held_out"]["chunker"]}
    return None


# --- the experiment ---------------------------------------------------------------------------------


def experiment(aws: Aws, commit: str, documents: Sequence[dict], folder: Path, queries: Sequence[Query]) -> dict:
    """Measure, choose, look at the held-out queries once. Returns the result and stores nothing."""
    # The search returns reviewed text only, so an unreviewed document is neither embedded nor a wrong answer.
    reviewed = [document for document in documents if document["trust"] == contract.TRUSTED]
    documents = sorted(reviewed, key=lambda document: document["doc_id"])
    texts = {document["doc_id"]: (folder / document["doc_id"]).read_bytes().decode("utf-8") for document in documents}
    chunk_sets = split(documents, texts)
    for chunker, planned in size(chunk_sets).items():
        print(f"{chunker}: {planned['texts']} texts, about {planned['est_tokens']} tokens")

    tuning = [query for query in queries if query.split == "tuning"]
    held_out = [query for query in queries if query.split == "held_out"]
    embedded = measure.query_embeddings(aws, tuning)
    vectors, rows = {}, {}
    for chunker, chunks in chunk_sets.items():
        found = [build_index.embedding(aws, chunk) for chunk in chunks]
        vectors[chunker] = np.asarray([one.vector for one in found])
        tokens = sum(one.tokens for one in found)
        arms = {
            ARM: rank(chunks, vectors[chunker], tuning, embedded),
            HYBRID_ARM: rank_hybrid(aws, chunks, found, tuning, embedded),
        }
        rows[chunker] = {
            "chunker": chunker,
            "chunks": len(chunks),
            "tokens": tokens,
            "tokens_new": new_tokens(found),
            "cost_usd": build_index.usd(tokens),
            "tuning": evaluate.evaluate(chunks, queries, arms, held_out=False),
        }
    chosen = choose({chunker: (tuning_hits(row), row["tokens"]) for chunker, row in rows.items()})

    earlier = scored_before(aws, held_out)
    looked = None
    if earlier is None:
        embedded |= measure.query_embeddings(aws, held_out)
        ranking = rank(chunk_sets[chosen], vectors[chosen], queries, embedded)
        scored = evaluate.evaluate(chunk_sets[chosen], queries, {ARM: ranking}, held_out=True)
        looked = {"chunker": chosen, **scored["splits"]["held_out"]}
    return {
        "commit": commit,
        "model_id": contract.MODEL_ID,
        "dimension": contract.DIMENSION,
        "usd_per_million_tokens": str(build_index.USD_PER_MILLION_TOKENS),
        "documents": len(documents),
        "documents_cut_by_doc1": sum(doc_chars_cut(document, texts[document["doc_id"]]) > 0 for document in documents),
        "query_tokens_new": new_tokens(list(embedded.values())),
        "chunkers": list(rows.values()),
        "rule": RULE,
        "chosen": chosen,
        "held_out": looked,
        "held_out_scored_before": earlier,
    }


def store(aws: Aws, result: dict) -> None:
    body = (contract.canonical_json(result) + "\n").encode("utf-8")
    # The condition refuses the write if a result of this commit is there after all.
    build_index.write_object(aws, result_key(result["commit"]), body, "application/json", IfNoneMatch="*")
    write_local(body)


def write_local(body: bytes) -> None:
    contract.BUILD.mkdir(parents=True, exist_ok=True)
    (contract.BUILD / RESULT_FILE).write_bytes(body)


def score_cells(arm: Mapping) -> str:
    hits, means = evaluate.hits_cell, evaluate.mean_cell
    return (
        f"{hits(arm['hit_at_5'])} | {hits(arm['section_hit_at_5'])} | {means(arm['mrr_at_10'])} | "
        f"{means(arm['ndcg_at_5'])}"
    )


def report(result: Mapping) -> str:
    """The result as Markdown for the page of the run. Reads nothing but the result, so a stored one looks the same."""
    rows = {row["chunker"]: row for row in result["chunkers"]}
    chosen = result["chosen"]
    tuning = {chunker: row["tuning"]["splits"]["tuning"] for chunker, row in rows.items()}
    queries = len(tuning[chosen]["queries"])
    lines = [
        f"## Chunking experiment, commit `{result['commit'][:12]}`",
        "",
        f"{queries} tuning queries, {result['documents']} reviewed documents, exact ranking with NumPy.",
        "",
        "| Chunker | Arm | Chunks | Tokens embedded (new in this run) | Cost of the whole set, USD "
        "| Recall at 5 (hit@5) | Section hit@5 | MRR@10 | nDCG@5 |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for chunker, row in rows.items():
        paid = {ARM: (f"{row['tokens']} ({row['tokens_new']})", row["cost_usd"])}
        measured = [HYBRID_ARM] if HYBRID_ARM in tuning[chunker]["arms"] else []
        for arm in (ARM, *measured, "bm25", "random"):
            tokens, cost = paid.get(arm, ("none", "0"))
            lines.append(
                f"| `{chunker}` | {arm} | {row['chunks']} | {tokens} | {cost} "
                f"| {score_cells(tuning[chunker]['arms'][arm])} |"
            )
    spent = sum(row["tokens_new"] for row in rows.values()) + result["query_tokens_new"]
    best = max(tuning_hits(row) for row in rows.values())
    lines += [
        "",
        f"By the rule fixed before the first measurement ({result['rule']}) the choice is `{chosen}`, with "
        f"{tuning_hits(rows[chosen])} of {queries} hits and {rows[chosen]['tokens']} tokens; the best has "
        f"{best} of {queries}.",
        "",
        "Hits: exact 95 percent interval (Clopper-Pearson). MRR and nDCG: 95 percent bootstrap interval over the "
        "queries. Arm `random`: the expected number of hits, and the range that holds 95 percent of random orders.",
        "",
        f"New tokens in this run, queries included: {spent}, {build_index.usd(spent)} USD.",
    ]
    if any(HYBRID_ARM in split["arms"] for split in tuning.values()):
        lines.append(
            "Arm `hybrid`: one query of S3 Vectors with the vector and the words (reciprocal rank fusion), on a "
            "temporary index of the same chunks, so approximate. The choice does not use it, and it is not "
            "scored on the held-out queries."
        )
    if result["documents_cut_by_doc1"]:
        lines.append(
            f"`doc1` leaves out the end of {result['documents_cut_by_doc1']} documents: it stops at "
            f"{DOC_LIMIT} characters."
        )
    lines += ["", "### Held-out queries", ""]
    if looked := result["held_out"]:
        lines += [
            f"{len(looked['queries'])} queries, scored once, after the choice and for `{looked['chunker']}` only.",
            "",
            "| Arm | Recall at 5 (hit@5) | Section hit@5 | MRR@10 | nDCG@5 |",
            "|---|---|---|---|---|",
            *(f"| {arm} | {score_cells(looked['arms'][arm])} |" for arm in (ARM, "bm25", "random")),
        ]
    else:
        earlier = result["held_out_scored_before"]
        lines.append(
            f"Not scored: the experiment of commit `{earlier['commit'][:12]}` has scored them for "
            f"`{earlier['chunker']}`, and they count once."
        )
    return "\n".join(lines) + "\n"


# --- one hybrid query -------------------------------------------------------------------------------


def drop_index(aws: Aws, name: str) -> None:
    if build_index.index_exists(aws, name):
        build_index.delete_index(aws, name)


def create_text_index(aws: Aws, name: str, dimension: int, non_filterable: list[str]) -> None:
    """A temporary index whose key `text` can be searched by words too."""
    request = {
        "vectorBucketName": aws.vector_bucket,
        "indexName": name,
        "dataType": "float32",
        "dimension": dimension,
        "distanceMetric": "cosine",
        "metadataConfiguration": {
            "nonFilterableMetadataKeys": non_filterable,
            "textSearchConfigurations": [{"metadataKey": "text"}],
        },
        "tags": build_index.TAGS,
    }
    # The name may stay taken for a moment after a delete.
    build_index.patiently(aws, lambda: aws.vectors.create_index(**request), build_index.BUSY | {"ConflictException"})


def wait_until_searchable(aws: Aws, name: str) -> dict:
    """The attributes of the index once its text search serves queries. Until then a hybrid query is refused."""
    for _ in range(READY_CHECKS):
        index = aws.vectors.get_index(vectorBucketName=aws.vector_bucket, indexName=name)["index"]
        searchable = index["metadataConfiguration"]["textSearchConfigurations"]
        if all(field.get("status") != "BUILDING" for field in searchable):
            return index
        aws.sleep(READY_WAIT)
    raise BuildError(f"the text search of {name} is still being built after {READY_CHECKS * READY_WAIT:.0f} seconds")


def try_hybrid(aws: Aws) -> dict:
    """Send one query with a vector and a text, with the filter of the search. The index is always deleted.

    A ValidationException is an answer: this API does not take the request here. Any other error says nothing
    about hybrid search and ends the command.
    """
    name = measure.temporary_index("hybrid")
    target = {"vectorBucketName": aws.vector_bucket, "indexName": name}
    vector, text = HYBRID_QUERY
    drop_index(aws, name)  # what a killed run left behind
    step = "CreateIndex"
    try:
        create_text_index(aws, name, len(vector), ["text"])
        step = "GetIndex"
        index = wait_until_searchable(aws, name)
        step = "PutVectors"
        vectors = [
            {"key": key, "data": {"float32": values}, "metadata": {"text": words, "trust": trust}}
            for key, values, words, trust in HYBRID_VECTORS
        ]
        build_index.patiently(aws, lambda: aws.vectors.put_vectors(**target, vectors=vectors))
        step = "QueryVectors"
        query = {
            **target,
            "topK": len(HYBRID_VECTORS),
            "queryVector": {"float32": vector},
            "queryTexts": [{"text": text, "metadataKey": "text"}],
            "filter": measure.TRUSTED_ONLY,
            "returnDistance": True,  # without it the answer need not hold a vector distance
            "returnScores": True,
        }
        answer = build_index.patiently(aws, lambda: aws.vectors.query_vectors(**query))
    except Exception as error:
        if contract.error_code(error) != "ValidationException":
            raise
        return {"refused_at": step, "code": "ValidationException"}
    finally:
        drop_index(aws, name)
    return {"index_mode": index.get("indexMode"), "results": [hybrid_result(found) for found in answer["vectors"]]}


def hybrid_result(found: Mapping) -> dict:
    scores = found.get("scores", {})
    return {
        "key": found["key"],
        "fused": scores.get("fused"),
        "bm25": next((one["score"] for one in scores.get("bm25Scores", [])), None),
        # The API reference puts it among the scores, the user guide asks for it with returnDistance.
        "vector_distance": scores.get("vectorDistance", found.get("distance")),
    }


def hybrid_report(outcome: Mapping) -> str:
    head = "## One hybrid query in S3 Vectors\n\n"
    if "code" in outcome:
        return f"{head}Refused: `{outcome['code']}` at `{outcome['refused_at']}`. The temporary index is deleted.\n"
    results = outcome["results"]
    unreviewed = {key for key, _, _, trust in HYBRID_VECTORS if trust != contract.TRUSTED}

    def cell(value: float | None) -> str:
        return "none" if value is None else f"{value:.4f}"

    return (
        f"{head}Accepted: a vector, a text and the filter on `trust` in one request, on {len(HYBRID_VECTORS)} made-up "
        f"texts in an index of mode `{outcome['index_mode']}`.\n\n"
        "| Rank | Text | Fused score | BM25 | Vector distance |\n|---|---|---|---|---|\n"
        + "".join(
            f"| {place} | {found['key']} | {cell(found['fused'])} | {cell(found['bm25'])} "
            f"| {cell(found['vector_distance'])} |\n"
            for place, found in enumerate(results, 1)
        )
        + f"\nResults with a fused score: {sum(found['fused'] is not None for found in results)} of {len(results)}, "
        f"with a BM25 score: {sum(found['bm25'] is not None for found in results)} of {len(results)}. "
        f"Unreviewed texts returned: {sum(found['key'] in unreviewed for found in results)}. "
        "The temporary index is deleted.\n"
    )


# --- command ----------------------------------------------------------------------------------------


def main(argv: Sequence[str] | None = None, aws: Aws | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m kb.experiment", description=__doc__.splitlines()[0])
    parser.add_argument("--hybrid", action="store_true", help="only try one hybrid query on a temporary index")
    args = parser.parse_args(argv)

    def action() -> int:
        if args.hybrid:
            build_index.publish(hybrid_report(try_hybrid(aws or build_index.connect())))
            return 0
        try:
            queries = evaluate.load_golden(contract.GOLDEN)
            refuse_draft(queries)
            commit = commit_of_the_run()
            connected = aws or build_index.connect()
            if stored := build_index.read_object(connected, result_key(commit)):
                write_local(stored)
                print("this commit was measured before: nothing is measured or paid, this is the stored result")
                build_index.publish(report(json.loads(stored)))
                return 0
            documents = list(contract.read_ndjson(contract.DOCUMENTS))
            result = experiment(connected, commit, documents, contract.DOCS, queries)
        except evaluate.EvaluationError as error:  # its texts are ours: IDs of queries, documents and chunks
            raise BuildError(str(error)) from error
        store(connected, result)
        build_index.publish(report(result))
        return 0

    return build_index.guarded("experiment", action)


if __name__ == "__main__":
    sys.exit(main())

"""Score rankings against the golden queries (PLAN.md, phase 2 items 1 and 2).

    python -m kb.evaluate [--held-out] [--json out.json] [--ranking NAME=FILE] [--exclude-doc DOC_ID]

A ranking is only `{query id: [chunk_id, best first]}`. Where it comes from does not matter: BM25 is
computed here, and the NumPy replay of embeddings or recorded S3 Vectors results come in through the
`rankings` argument of `evaluate`, or as a JSON file of that shape through --ranking. Such a list should
hold at least ten chunks after the documents in `ignore_docs` are removed, more is fine.

Two safeguards protect the numbers:

* DRAFT. The output is marked unless the owner has reviewed every query and labelled exactly ten as
  held out. In a draft a query without a split counts as tuning. In a final run it is an error.
* Held-out queries. They are not scored unless --held-out asks for it, and the output says which it was.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import yaml

from kb import bm25, contract, metrics

HELD_OUT_QUERIES = 10
MAX_QUERY_CHARS = 500  # the limit of the search function
ORIGINS = ("alert", "drill", "incident", "decision", "operations")
SPLITS = (None, "tuning", "held_out")

Ranking = Mapping[str, Sequence[str]]


class EvaluationError(Exception):
    """The input does not allow an honest number."""


@dataclass(frozen=True)
class Query:
    id: str
    text: str
    relevant_docs: tuple[str, ...]
    relevant_sections: tuple[tuple[str, str], ...]
    ignore_docs: tuple[str, ...]
    split: str | None
    reviewed: bool


# --- input ------------------------------------------------------------------------------------------


def parse_golden(data: object) -> list[Query]:
    """Check the golden file strictly: a misspelt key would silently change what is measured."""
    if not isinstance(data, dict) or data.get("version") != 1 or not isinstance(data.get("queries"), list):
        raise EvaluationError("golden file: expected `version: 1` and a list `queries`")
    required = {"id", "query", "origin", "relevant_docs", "split", "reviewed"}
    allowed = required | {"relevant_sections", "ignore_docs", "note"}
    queries: list[Query] = []
    for number, item in enumerate(data["queries"], start=1):
        name = item.get("id", f"number {number}") if isinstance(item, dict) else f"number {number}"

        def check(condition: object, problem: str, name: object = name) -> None:
            if not condition:
                raise EvaluationError(f"golden file, query {name}: {problem}")

        check(isinstance(item, dict), "not a mapping")
        check(not required - item.keys(), f"missing {sorted(required - item.keys())}")
        check(not item.keys() - allowed, f"unknown keys {sorted(item.keys() - allowed)}")
        check(isinstance(item["id"], str) and item["id"], "id must be a text")
        check(isinstance(item["query"], str) and item["query"].strip(), "query is empty")
        check(len(item["query"]) <= MAX_QUERY_CHARS, f"query is longer than {MAX_QUERY_CHARS} characters")
        check(item["origin"] in ORIGINS, f"origin must be one of {ORIGINS}")
        check(item["split"] in SPLITS, "split must be null, tuning or held_out")
        check(isinstance(item["reviewed"], bool), "reviewed must be true or false")
        relevant, ignored = item["relevant_docs"], item.get("ignore_docs") or []
        for key, docs in (("relevant_docs", relevant), ("ignore_docs", ignored)):
            check(isinstance(docs, list) and all(isinstance(doc, str) for doc in docs), f"{key} must be a list of IDs")
            check(len(set(docs)) == len(docs), f"{key} names a document twice")
        check(relevant, "relevant_docs is empty")
        check(not set(relevant) & set(ignored), "a document is both relevant and ignored")
        sections = item.get("relevant_sections") or []
        for section in sections:
            check(isinstance(section, dict) and section.keys() == {"doc_id", "section"}, "bad relevant_sections")
            check(isinstance(section["section"], str) and section["section"].strip(), "a relevant section has no name")
            check(section["doc_id"] in relevant, f"section of {section['doc_id']}, which is not in relevant_docs")
        queries.append(
            Query(
                id=item["id"],
                text=item["query"],
                relevant_docs=tuple(relevant),
                relevant_sections=tuple((section["doc_id"], section["section"]) for section in sections),
                ignore_docs=tuple(ignored),
                split=item["split"],
                reviewed=item["reviewed"],
            )
        )
    ids = [query.id for query in queries]
    if len(set(ids)) != len(ids):
        raise EvaluationError(f"golden file: repeated IDs {sorted({i for i in ids if ids.count(i) > 1})}")
    return queries


def load_golden(path: Path) -> list[Query]:
    return parse_golden(yaml.safe_load(path.read_text(encoding="utf-8")))


def draft_reasons(queries: Sequence[Query]) -> list[str]:
    reasons = []
    reviewed = sum(query.reviewed for query in queries)
    held_out = sum(query.split == "held_out" for query in queries)
    if reviewed < len(queries) or not queries:
        reasons.append(f"{reviewed} of {len(queries)} queries reviewed by the owner")
    if held_out != HELD_OUT_QUERIES:
        reasons.append(f"{held_out} queries held out, {HELD_OUT_QUERIES} expected")
    return reasons


# --- arms -------------------------------------------------------------------------------------------


def rank_bm25(chunks: Sequence[Mapping], queries: Sequence[Query]) -> dict[str, list[str]]:
    index = bm25.BM25(chunks)
    return {query.id: index.rank(query.text) for query in queries}


def _proportion(hits: int, of: int) -> dict:
    return {"hits": hits, "of": of, "interval": list(metrics.clopper_pearson(hits, of)), "method": "clopper-pearson"}


def _mean(values: Sequence[float]) -> dict:
    return {
        "value": sum(values) / len(values),
        "interval": list(metrics.bootstrap_mean(values)),
        "method": "percentile bootstrap over queries",
    }


def score_ranking(ranking: Ranking, queries: Sequence[Query], chunks: Mapping[str, Mapping]) -> dict:
    """All metrics of one arm. `chunks` maps chunk_id to the chunk record."""
    per_query = []
    for query in queries:
        if query.id not in ranking:
            raise EvaluationError(f"the ranking has no list for query {query.id}")
        ids = list(ranking[query.id])
        if len(set(ids)) != len(ids):
            raise EvaluationError(f"query {query.id}: the ranking repeats a chunk")
        if unknown := [chunk_id for chunk_id in ids if chunk_id not in chunks]:
            raise EvaluationError(f"query {query.id}: the ranking names chunks that are not in the input: {unknown[:3]}")
        ranked = metrics.without_ignored([chunks[chunk_id] for chunk_id in ids], query.ignore_docs)
        per_query.append(
            {
                "id": query.id,
                "ranked": len(ranked),
                "first_relevant_rank": metrics.first_relevant_rank(ranked, query.relevant_docs),
                "hit": metrics.hit(ranked, query.relevant_docs),
                "reciprocal_rank": metrics.reciprocal_rank(ranked, query.relevant_docs),
                "ndcg": metrics.ndcg(ranked, query.relevant_docs),
                "section_hit": metrics.section_hit(ranked, query.relevant_sections)
                if query.relevant_sections
                else None,
                "top": [{"chunk_id": chunk["chunk_id"], "doc_id": chunk["doc_id"]} for chunk in ranked[: metrics.K]],
            }
        )
    sections = [entry["section_hit"] for entry in per_query if entry["section_hit"] is not None]
    # One chunk per document has no section to point at. "0 of 18" would read as a failure.
    has_sections = any(chunk["section"] for chunk in chunks.values())
    return {
        "hit_at_5": _proportion(sum(entry["hit"] for entry in per_query), len(per_query)),
        "section_hit_at_5": _proportion(sum(sections), len(sections)) if sections and has_sections else None,
        "mrr_at_10": _mean([entry["reciprocal_rank"] for entry in per_query]),
        "ndcg_at_5": _mean([entry["ndcg"] for entry in per_query]),
        "per_query": per_query,
    }


def random_baseline(queries: Sequence[Query], chunks: Sequence[Mapping]) -> dict:
    """What a random order of the same chunks gives: hits exactly, the two means by simulation."""
    rng = np.random.default_rng(metrics.SEED)
    probabilities, section_probabilities, reciprocal, gains = [], [], [], []
    for query in queries:
        pool = metrics.without_ignored(chunks, query.ignore_docs)
        relevant = sum(chunk["doc_id"] in query.relevant_docs for chunk in pool)
        probabilities.append(metrics.random_hit_probability(len(pool), relevant))
        if query.relevant_sections:
            named = sum(metrics.section_hit([chunk], query.relevant_sections) for chunk in pool)
            section_probabilities.append(metrics.random_hit_probability(len(pool), named))
        ranks, gain = metrics.simulate_random(pool, query.relevant_docs, rng)
        reciprocal.append(ranks)
        gains.append(gain)

    def expected(chances: Sequence[float]) -> dict:
        return {
            "expected_hits": sum(chances),
            "of": len(chances),
            "range": list(metrics.hit_count_range(chances)),
            "method": "exact, hypergeometric",
        }

    def simulated(samples: Sequence[np.ndarray]) -> dict:
        means = np.mean(samples, axis=0)  # one mean over the queries per random order
        return {
            "value": float(means.mean()),
            "interval": [float(end) for end in np.quantile(means, [0.025, 0.975])],
            "method": f"simulation, {metrics.RANDOM_SAMPLES} random orders",
        }

    has_sections = any(chunk["section"] for chunk in chunks)
    return {
        "hit_at_5": expected(probabilities),
        "section_hit_at_5": expected(section_probabilities) if section_probabilities and has_sections else None,
        "mrr_at_10": simulated(reciprocal),
        "ndcg_at_5": simulated(gains),
    }


# --- report -----------------------------------------------------------------------------------------


def evaluate(
    chunks: Sequence[Mapping],
    queries: Sequence[Query],
    rankings: Mapping[str, Ranking] | None = None,
    *,
    held_out: bool = False,
    exclude_docs: Collection[str] = (),
) -> dict:
    """The full report. `rankings` adds arms to `random` and `bm25`.

    `exclude_docs` serves the release gate (D7): a query that needs one of these documents is left out and
    listed, whether or not the document is in these chunks. So the gate can pass the same list for the old
    and the new version and compare the same queries.
    """
    if not chunks:
        raise EvaluationError("there are no chunks")
    by_id = {chunk["chunk_id"]: chunk for chunk in chunks}
    if len(by_id) != len(chunks):
        raise EvaluationError("two chunks have the same chunk_id")
    chunkers = sorted({chunk["chunker"] for chunk in chunks})
    if len(chunkers) != 1:
        raise EvaluationError(f"the chunks come from more than one chunker: {chunkers}")
    rankings = dict(rankings or {})
    if taken := {"random", "bm25"} & rankings.keys():
        raise EvaluationError(f"arm names already in use: {sorted(taken)}")

    reasons = draft_reasons(queries)
    if not reasons and (unlabelled := [query.id for query in queries if query.split is None]):
        raise EvaluationError(f"set split to tuning or held_out for: {', '.join(unlabelled)}")

    documents = {chunk["doc_id"] for chunk in chunks}
    excluded = [query for query in queries if set(query.relevant_docs) & set(exclude_docs)]
    counted = [query for query in queries if query not in excluded]
    if missing := {q.id: gone for q in counted if (gone := sorted(set(q.relevant_docs) - documents))}:
        details = "; ".join(f"{name}: {', '.join(docs)}" for name, docs in sorted(missing.items()))
        raise EvaluationError(f"relevant documents that are not in the chunks: {details}")

    groups = {"tuning": [query for query in counted if query.split != "held_out"]}
    held_out_queries = [query for query in counted if query.split == "held_out"]
    if not groups["tuning"]:
        raise EvaluationError("there is no tuning query to score")
    if held_out:
        groups["held_out"] = held_out_queries

    splits: dict[str, dict] = {}
    for name, group in groups.items():
        arms: dict[str, dict] = {}
        if group:
            arms["random"] = random_baseline(group, chunks)
            for arm, ranking in {"bm25": rank_bm25(chunks, group), **rankings}.items():
                arms[arm] = score_ranking(ranking, group, by_id)
        splits[name] = {"queries": [query.id for query in group], "arms": arms}

    shown = [query for group in groups.values() for query in group]
    unknown_sections = [
        {"id": query.id, "doc_id": doc_id, "section": section}
        for query in shown
        for doc_id, section in query.relevant_sections
        if not any(metrics.in_section(chunk, doc_id, section) for chunk in chunks)
    ]
    return {
        "draft": bool(reasons),
        "draft_reasons": reasons,
        "held_out_looked_at": held_out,
        "held_out_queries": len(held_out_queries),
        "chunker": chunkers[0],
        "chunks": len(chunks),
        "documents": len(documents),
        "est_tokens": sum(chunk["est_tokens"] for chunk in chunks),
        "chunk_ids_sha256": contract.sha256_text(contract.canonical_json(sorted(by_id))),
        "excluded_queries": [
            {"id": query.id, "documents": sorted(set(query.relevant_docs) & set(exclude_docs))} for query in excluded
        ],
        "queries_with_ignored_documents": [query.id for query in shown if query.ignore_docs],
        "sections_not_found": unknown_sections,
        "parameters": {
            "k": metrics.K,
            "mrr_depth": metrics.DEPTH,
            "confidence": metrics.CONFIDENCE,
            "bm25_k1": bm25.K1,
            "bm25_b": bm25.B,
            "seed": metrics.SEED,
            "bootstrap_samples": metrics.BOOTSTRAP_SAMPLES,
            "random_samples": metrics.RANDOM_SAMPLES,
        },
        "splits": splits,
    }


def hits_cell(result: dict | None) -> str:
    if result is None:
        return "n/a"
    if "expected_hits" in result:
        low, high = result["range"]
        return f"expected {result['expected_hits']:.1f} of {result['of']} ({low} to {high})"
    low, high = result["interval"]
    return f"{result['hits']} of {result['of']} ({low * 100:.0f} to {high * 100:.0f} %)"


def mean_cell(result: dict) -> str:
    low, high = result["interval"]
    return f"{result['value']:.2f} ({low:.2f} to {high:.2f})"


def to_markdown(report: dict) -> str:
    """One table, with everything a reader needs to judge it above and below."""
    lines: list[str] = []
    if report["draft"]:
        lines += [f"**DRAFT, not a result:** {'; '.join(report['draft_reasons'])}.", ""]
    lines += [
        f"Chunker `{report['chunker']}`: {report['chunks']} chunks of {report['documents']} documents, "
        f"about {report['est_tokens']} tokens.",
        "",
        "| Queries | Arm | Recall at 5 (hit@5) | Section hit@5 | MRR@10 | nDCG@5 |",
        "|---|---|---|---|---|---|",
    ]
    mark = ", DRAFT" if report["draft"] else ""
    for split, label in (("tuning", "tuning"), ("held_out", "held out")):
        group = report["splits"].get(split, {"arms": {}, "queries": []})
        for arm, result in group["arms"].items():
            lines.append(
                f"| {label} ({len(group['queries'])}{mark}) | {arm} | {hits_cell(result['hit_at_5'])} "
                f"| {hits_cell(result['section_hit_at_5'])} | {mean_cell(result['mrr_at_10'])} "
                f"| {mean_cell(result['ndcg_at_5'])} |"
            )
    lines += [
        "",
        "Hits: exact 95 percent interval (Clopper-Pearson). MRR and nDCG: 95 percent bootstrap interval over "
        "the queries. Arm `random`: the exact expected number of hits, simulated means, and in brackets the "
        "range that holds 95 percent of random orders.",
        "",
    ]
    looked = "looked at" if report["held_out_looked_at"] else "not scored"
    lines.append(f"The {report['held_out_queries']} held-out queries were {looked} in this run.")
    if report["excluded_queries"]:
        names = "; ".join(f"{q['id']} ({', '.join(q['documents'])})" for q in report["excluded_queries"])
        lines.append(f"Left out because of an excluded document: {names}.")
    if report["queries_with_ignored_documents"]:
        lines.append(f"Queries with ignored documents: {', '.join(report['queries_with_ignored_documents'])}.")
    for item in report["sections_not_found"]:
        lines.append(f"Warning: no chunk of {item['doc_id']} has the section \"{item['section']}\" ({item['id']}).")
    return "\n".join(lines) + "\n"


def _ranking_argument(value: str) -> tuple[str, Ranking]:
    name, separator, path = value.partition("=")
    if not (name and separator and path):
        raise argparse.ArgumentTypeError("expected NAME=FILE")
    return name, json.loads(Path(path).read_text(encoding="utf-8"))


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m kb.evaluate", description="Score rankings offline.")
    parser.add_argument("--chunks", type=Path, default=contract.CHUNKS)
    parser.add_argument("--golden", type=Path, default=contract.GOLDEN)
    parser.add_argument("--ranking", type=_ranking_argument, action="append", default=[], metavar="NAME=FILE")
    parser.add_argument("--held-out", action="store_true", help="also score the held-out queries, and record it")
    parser.add_argument(
        "--exclude-doc", action="append", default=[], metavar="DOC_ID", help="leave out queries that need this document"
    )
    parser.add_argument("--json", type=Path, help="also write the full report, with one entry per query")
    args = parser.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8", newline="\n")  # the table is redirected into files
    try:
        report = evaluate(
            list(contract.read_ndjson(args.chunks)),
            load_golden(args.golden),
            dict(args.ranking),
            held_out=args.held_out,
            exclude_docs=args.exclude_doc,
        )
    except EvaluationError as error:
        parser.exit(2, f"error: {error}\n")
    print(to_markdown(report), end="")
    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_bytes((json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

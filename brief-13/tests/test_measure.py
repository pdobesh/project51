"""Query vectors, rankings and vector files."""

from __future__ import annotations

import numpy as np
import pytest

from kb import build_index, contract, measure
from kb.evaluate import Query
from tests.fake_aws import Corpus, FakeAws, model_answer

TEXTS = {"a": ["start the timer", "check the disk"], "b": ["restart the pod now"]}


def query(name: str, text: str) -> Query:
    return Query(name, text, ("demo/a.md",), (), (), None, False)


@pytest.fixture
def fake() -> FakeAws:
    return FakeAws()


@pytest.fixture
def built(fake, tmp_path) -> Corpus:
    corpus = Corpus(tmp_path / "docs", TEXTS)
    build_index.build(fake.aws(), 1, corpus.chunks, corpus.documents, corpus.folder)
    return corpus


def test_a_query_is_embedded_like_the_search_does_it_and_paid_for_once(fake):
    queries = [query("q1", "timer stopped"), query("q2", "disk full")]
    first = measure.query_embeddings(fake.aws(), queries)
    again = measure.query_embeddings(fake.aws(), queries)
    assert first["q1"].vector == model_answer("timer stopped")["embedding"]
    assert [found.reused for found in first.values()] == [False, False]
    assert [found.reused for found in again.values()] == [True, True]
    request = next(request for name, request in fake.calls if name == "invoke_model")
    assert request == contract.embedding_request("timer stopped")


def test_without_the_cache_nothing_is_read_or_kept(fake):
    measure.query_embeddings(fake.aws(), [query("q1", "timer stopped")], use_cache=False)
    assert fake.objects == {} and fake.count("get_object") == 0


def test_the_index_and_numpy_agree(fake, built):
    vector = model_answer("timer stopped")["embedding"]
    ids = [chunk["chunk_id"] for chunk in built.chunks]
    matrix = [fake.indexes["rl-kb-v1"][chunk_id]["data"]["float32"] for chunk_id in ids]
    exact = measure.rank_exactly(ids, matrix, vector)
    asked = measure.search_index(fake.aws(), "rl-kb-v1", vector)
    assert [hit.chunk_id for hit in exact] == [hit.chunk_id for hit in asked]
    assert [hit.distance for hit in exact] == pytest.approx([hit.distance for hit in asked])


def test_the_filter_is_on_unless_it_is_switched_off(fake, tmp_path):
    corpus = Corpus(tmp_path / "docs", TEXTS, trust="unreviewed")
    build_index.build(fake.aws(), 1, corpus.chunks, corpus.documents, corpus.folder)
    vector = model_answer("timer")["embedding"]
    assert measure.search_index(fake.aws(), "rl-kb-v1", vector) == []
    assert len(measure.search_index(fake.aws(), "rl-kb-v1", vector, metadata_filter=None)) == 3


def test_equal_distances_are_ordered_by_id():
    rows = [[1.0] * contract.DIMENSION] * 3
    assert [hit.chunk_id for hit in measure.rank_exactly(["c", "a", "b"], rows, rows[0])] == ["a", "b", "c"]


def test_a_vector_file_gives_back_what_the_index_holds():
    rows = np.random.default_rng(1).normal(size=(3, contract.DIMENSION)).astype("<f4")
    data = measure.pack_vectors(rows.tolist())
    assert len(data) == 3 * contract.DIMENSION * 4
    assert np.array_equal(measure.unpack_vectors(data, 3), rows)
    with pytest.raises(build_index.BuildError, match="expected 4 rows"):
        measure.unpack_vectors(data, 4)


def test_recorded_results_name_the_query_by_hash(fake, built):
    asked = [query("q1", "timer stopped")]
    hits = {"q1": measure.search_index(fake.aws(), "rl-kb-v1", model_answer("timer stopped")["embedding"])}
    recorded = measure.recorded_results("rl-kb-v1", asked, hits)
    (entry,) = recorded["queries"]
    assert entry["query_sha256"] == contract.sha256_text("timer stopped")
    assert [result["chunk_id"] for result in entry["results"]] == measure.as_ranking(hits)["q1"]
    assert "timer stopped" not in str(recorded)

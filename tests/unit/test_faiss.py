import pytest

from tools.faiss_retriever import FaissRetriever

DOCS = ["Acme raised the price of its pro plan to 20 dollars.",
        "The weather in Paris is rainy in November.",
        "Regulators fined the bank for money laundering violations."]


@pytest.fixture
def r(tmp_path):
    return FaissRetriever(tmp_path / "i" / "internal.index")


def test_add_search_nearest(r):
    assert r.add(DOCS) == [0, 1, 2]
    assert r.search("how much does the Acme pro plan cost", k=3)[0][0] == 0


def test_save_load_survives_restart(r):
    r.add(DOCS)
    r.save()
    again = FaissRetriever(r.path)
    assert again.ntotal == 3 and again.search("bank fined for laundering")[0][0] == 2


def test_floor_applied(r):
    r.add(DOCS)
    assert r.search("quantum chromodynamics lattice gauge", min_score=0.9) == []


def test_consistency_and_rebuild(r):
    r.add(DOCS)
    assert r.is_consistent(3) and not r.is_consistent(2)
    assert r.rebuild([DOCS[0], DOCS[2]]) == [0, 1] and r.is_consistent(2)
    assert FaissRetriever(r.path).ntotal == 2

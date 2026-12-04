"""Retrieval layer: fusion behaviour and graceful degradation (no model download)."""
from __future__ import annotations

import hashlib

from langchain_core.embeddings import Embeddings

from triage.config import Settings
from triage.kb import KBIndex
from triage.retrieval import BM25Retriever, DenseRetriever, HybridRetriever, build_retriever


class HashEmbeddings(Embeddings):
    """Deterministic bag-of-words hashing embedder: enough to exercise the dense leg."""
    dim = 64

    def _v(self, text: str) -> list[float]:
        v = [0.0] * self.dim
        for w in text.lower().split():
            v[int(hashlib.md5(w.encode()).hexdigest(), 16) % self.dim] += 1.0
        return v

    def embed_documents(self, texts):
        return [self._v(t) for t in texts]

    def embed_query(self, text):
        return self._v(text)


def kb():
    return KBIndex(Settings().kb_dir)


def test_bm25_only_when_embeddings_disabled(monkeypatch):
    monkeypatch.setenv("DISABLE_EMBEDDINGS", "1")
    r = build_retriever(kb(), "hybrid")
    assert r.dense is None and r.mode.startswith("bm25")
    docs = r.search("import error I-104")
    assert docs[0].metadata["id"].endswith("#common-error-codes")


def test_hybrid_convex_and_rrf_return_k_unique_docs():
    k = kb()
    dense = DenseRetriever.build(k, HashEmbeddings())
    for fusion in ("convex", "rrf"):
        h = HybridRetriever(kb=k, bm25=BM25Retriever(kb=k), dense=dense, fusion=fusion, k=3)
        docs = h.search("API 401 sandbox key production", "Getting 401 Unauthorized with my sandbox key")
        ids = [d.metadata["id"] for d in docs]
        assert len(ids) == 3 == len(set(ids)) and all(d.metadata["leg"] == "hybrid" for d in docs)


def test_convex_keeps_a_strong_lexical_winner():
    """A section BM25 ranks first by a wide margin must survive fusion even if the dense leg misses it."""
    k = kb()
    dense = DenseRetriever.build(k, HashEmbeddings())
    h = HybridRetriever(kb=k, bm25=BM25Retriever(kb=k), dense=dense, fusion="convex", k=3)
    top_bm25 = BM25Retriever(kb=k).invoke("I-104 error code import")[0].metadata["id"]
    ids = [d.metadata["id"] for d in h.search("I-104 error code import", "zzz unrelated words qqq")]
    assert top_bm25 in ids


def test_multi_query_lexical_leg_unions_rewrites():
    k = kb()
    h = HybridRetriever(kb=k, bm25=BM25Retriever(kb=k), dense=None, k=4)
    one = {d.metadata["id"] for d in h.search("I-104 error code import")}
    both = {d.metadata["id"] for d in h.search(["I-104 error code import", "SSO Okta single sign-on"])}
    assert any(i.endswith("#common-error-codes") for i in both) and any(i.endswith("#single-sign-on-sso") for i in both)
    assert not any(i.endswith("#single-sign-on-sso") for i in one)

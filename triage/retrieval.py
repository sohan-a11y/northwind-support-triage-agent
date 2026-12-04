"""LangChain retrieval layer: BM25 + dense embeddings fused with Reciprocal Rank Fusion.

Everything here is a standard LangChain `BaseRetriever` / `Embeddings`, so any leg can
be swapped for a hosted vector DB (pgvector, Qdrant, OpenSearch) or an embeddings API
without touching the pipeline.

  * Lexical leg  - SQLite FTS5 BM25 with Porter stemming (exact tokens: I-104, 401, "Match All").
                   Queried with the LLM's English `kb_query` + subject.
  * Dense leg    - multilingual MiniLM (ONNX int8 via fastembed, CPU, ~30 ms/query).
                   Queried with the raw ticket text, so it works in the customer's language.
  * Fusion       - convex combination of min-max-normalised leg scores (default) or weighted
                   Reciprocal Rank Fusion (k=60); optional product-area boost (off by default). Convex keeps
                   each leg's confidence margin; RRF keeps only ranks (see eval_retrieval.py).

If the embedding model is unavailable (no `fastembed`, no network for the first
download, serverless size limits) the hybrid retriever degrades to BM25 and says so.
"""
from __future__ import annotations

import hashlib
import logging
import os
from pathlib import Path
from typing import Any

from langchain_core.callbacks import CallbackManagerForRetrieverRun
from langchain_core.documents import Document
from langchain_core.embeddings import Embeddings
from langchain_core.retrievers import BaseRetriever
from langchain_core.vectorstores import InMemoryVectorStore
from pydantic import ConfigDict

from .kb import KBIndex

log = logging.getLogger("triage.retrieval")
DEFAULT_EMBED_MODEL = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"


class FastEmbedEmbeddings(Embeddings):
    """Minimal LangChain Embeddings adapter over fastembed (ONNX, CPU, no torch)."""

    def __init__(self, model_name: str = DEFAULT_EMBED_MODEL, cache_dir: str | None = None):
        from fastembed import TextEmbedding  # optional dependency
        self.model_name = model_name
        self._m = TextEmbedding(model_name, cache_dir=cache_dir)

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [v.tolist() for v in self._m.embed(texts)]

    def embed_query(self, text: str) -> list[float]:
        return next(iter(self._m.embed([text]))).tolist()


def _doc(kb: KBIndex, sid: str, score: float, leg: str) -> Document:
    s = kb.by_id[sid]
    return Document(page_content=s.text, id=sid,
                    metadata={"id": sid, "file": s.file, "area": s.area, "score": round(score, 4), "leg": leg})


class BM25Retriever(BaseRetriever):
    """Lexical leg over the KB's SQLite FTS5 index."""
    model_config = ConfigDict(arbitrary_types_allowed=True)
    kb: Any
    k: int = 8

    def _get_relevant_documents(self, query: str, *, run_manager: CallbackManagerForRetrieverRun | None = None):
        return [_doc(self.kb, r["id"], r["score"], "bm25") for r in self.kb.search(query, k=self.k)]


class DenseRetriever(BaseRetriever):
    """Semantic leg: LangChain InMemoryVectorStore over section embeddings."""
    model_config = ConfigDict(arbitrary_types_allowed=True)
    kb: Any
    store: Any
    k: int = 8

    @classmethod
    def build(cls, kb: KBIndex, embeddings: Embeddings, k: int = 8) -> "DenseRetriever":
        store = InMemoryVectorStore(embeddings)
        store.add_documents([Document(page_content=s.text, id=s.id, metadata={"id": s.id}) for s in kb.sections])
        return cls(kb=kb, store=store, k=k)

    def _get_relevant_documents(self, query: str, *, run_manager: CallbackManagerForRetrieverRun | None = None):
        hits = self.store.similarity_search_with_score(query, k=self.k)
        return [_doc(self.kb, d.metadata["id"], sc, "dense") for d, sc in hits]


class HybridRetriever(BaseRetriever):
    """Fuses the two legs (convex score fusion or weighted RRF); optional product-area boost."""
    model_config = ConfigDict(arbitrary_types_allowed=True)
    kb: Any
    bm25: Any
    dense: Any = None
    weights: tuple[float, float] = (0.5, 0.5)
    fusion: str = "convex"  # convex | rrf
    rrf_k: int = 60
    area_boost: float = 0.0  # off: an ablation showed it only hurts when the predicted area is wrong
    k: int = 3

    @property
    def mode(self) -> str:
        return "hybrid" if self.dense is not None else "bm25 (dense unavailable)"

    def search(self, lexical_query: str | list[str], semantic_query: str | None = None, area: str | None = None,
               k: int | None = None) -> list[Document]:
        """`lexical_query` may be several rewrites (e.g. one per self-consistency sample):
        their BM25 legs share the lexical weight, which makes retrieval robust to the
        wording of any single rewrite (multi-query retrieval)."""
        k = k or self.k
        queries = [lexical_query] if isinstance(lexical_query, str) else list(dict.fromkeys(lexical_query))
        legs = [(self.bm25.invoke(q), self.weights[0] / len(queries)) for q in queries]
        if self.dense is not None:
            legs.append((self.dense.invoke(semantic_query or queries[0]), self.weights[1]))
        fused: dict[str, float] = {}
        for docs, w in legs:
            if self.fusion == "rrf":
                for rank, d in enumerate(docs):
                    fused[d.metadata["id"]] = fused.get(d.metadata["id"], 0.0) + w / (self.rrf_k + rank + 1)
                continue
            scores = [d.metadata["score"] for d in docs]
            lo, hi = (min(scores), max(scores)) if scores else (0.0, 1.0)
            for d in docs:
                norm = (d.metadata["score"] - lo) / (hi - lo) if hi > lo else 1.0
                fused[d.metadata["id"]] = fused.get(d.metadata["id"], 0.0) + w * norm
        if area:
            for sid in fused:
                if self.kb.by_id[sid].area == area:
                    fused[sid] *= 1 + self.area_boost
        ranked = sorted(fused.items(), key=lambda x: -x[1])[:k]
        return [_doc(self.kb, sid, sc, "hybrid" if self.dense is not None else "bm25") for sid, sc in ranked]

    def _get_relevant_documents(self, query: str, *, run_manager: CallbackManagerForRetrieverRun | None = None):
        return self.search(query)


def build_retriever(kb: KBIndex, mode: str = "hybrid", k: int = 3, cache_dir: str | Path | None = None,
                    embed_model: str | None = None, fusion: str = "convex",
                    weights: tuple[float, float] = (0.5, 0.5)) -> HybridRetriever:
    """mode: hybrid | bm25 | dense. Never raises for a missing embedding model; degrades to BM25."""
    bm25 = BM25Retriever(kb=kb)
    dense = None
    if mode in ("hybrid", "dense") and os.environ.get("DISABLE_EMBEDDINGS") != "1":
        try:
            emb = FastEmbedEmbeddings(embed_model or os.environ.get("EMBED_MODEL", DEFAULT_EMBED_MODEL),
                                      cache_dir=str(cache_dir) if cache_dir else None)
            dense = DenseRetriever.build(kb, emb)
        except Exception as e:  # noqa: BLE001 - ImportError, download failure, ONNX error
            log.warning("dense retrieval unavailable (%s: %s); using BM25 only", type(e).__name__, str(e)[:120])
    if mode == "dense" and dense is not None:
        weights = (0.0, 1.0)
    elif mode == "bm25":
        dense = None
    return HybridRetriever(kb=kb, bm25=bm25, dense=dense, weights=weights, k=k, fusion=fusion)


def docs_to_dicts(docs: list[Document]) -> list[dict]:
    return [{"id": d.metadata["id"], "score": d.metadata["score"], "text": d.page_content} for d in docs]


def embed_cache_key(kb: KBIndex, model: str) -> str:
    return hashlib.sha256(f"{kb.sha}:{model}".encode()).hexdigest()[:12]

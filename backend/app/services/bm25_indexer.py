import re
import time
from typing import Optional

from rank_bm25 import BM25Okapi
from sqlmodel import Session

from app.models.db_models import BM25Epoch
from app.services.document_registry import engine


def tokenize(text: str) -> list[str]:
    text = re.sub(r"([a-z])([A-Z])", r"\1 \2", text)
    cleaned = re.sub(r"[^a-zA-Z0-9]", " ", text.lower())
    tokens = [t for t in cleaned.split() if len(t) >= 2]
    return tokens


class BM25Index:
    def __init__(self, chunks: list[dict], epoch: Optional[str] = None):
        self.chunks = chunks
        self.epoch = epoch
        self.tokenized_corpus = [tokenize(c["text"]) for c in chunks]
        if not self.tokenized_corpus or all(len(doc) == 0 for doc in self.tokenized_corpus):
            self.bm25: Optional[BM25Okapi] = None
        else:
            self.bm25 = BM25Okapi(self.tokenized_corpus)

    def search(self, query: str, top_k: int = 10) -> list[dict]:
        if not self.bm25 or not self.chunks:
            return []

        query_tokens = tokenize(query)
        if not query_tokens:
            return []

        scores = self.bm25.get_scores(query_tokens)
        scored_chunks = []
        for i, score in enumerate(scores):
            if score > 0.0:
                scored_chunks.append({
                    **self.chunks[i],
                    "bm25_score": float(score),
                })

        scored_chunks.sort(key=lambda x: x["bm25_score"], reverse=True)
        top_results = scored_chunks[:top_k]
        for rank, item in enumerate(top_results, start=1):
            item["sparse_rank"] = rank

        return top_results


_index_cache: dict[str, BM25Index] = {}
_epoch_table_ready = False


def _ensure_epoch_table() -> None:
    global _epoch_table_ready
    if not _epoch_table_ready:
        BM25Epoch.__table__.create(engine, checkfirst=True)
        _epoch_table_ready = True


def get_epoch(scope: str) -> str:
    _ensure_epoch_table()
    with Session(engine) as session:
        row = session.get(BM25Epoch, scope)
        return row.epoch if row else "0"


def get_cached_bm25_index(cache_key: str, epoch: str) -> Optional[BM25Index]:
    index = _index_cache.get(cache_key)
    if index is None or index.epoch != epoch:
        return None
    return index


def get_or_build_bm25_index(cache_key: str, chunks: list[dict], epoch: str) -> BM25Index:
    index = _index_cache.get(cache_key)
    if index is None or index.epoch != epoch or len(index.chunks) != len(chunks):
        index = BM25Index(chunks, epoch=epoch)
        _index_cache[cache_key] = index
    return index


def invalidate_bm25_cache(cache_key: Optional[str] = None) -> None:
    if cache_key:
        _index_cache.pop(cache_key, None)
    else:
        _index_cache.clear()

    _ensure_epoch_table()
    new_epoch = str(time.time_ns())
    scopes = [cache_key] if cache_key else ["doc:all"]
    with Session(engine) as session:
        for scope in scopes:
            row = session.get(BM25Epoch, scope)
            if row is None:
                session.add(BM25Epoch(scope=scope, epoch=new_epoch))
            else:
                row.epoch = new_epoch
        session.commit()

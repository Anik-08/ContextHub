import json
import threading
from typing import Any, Optional

import psycopg

from app.config import settings


EMBEDDING_DIM = 384

_schema_lock = threading.Lock()
_schema_ready = False


def _is_postgres_url(url: str) -> bool:
    return url.startswith(("postgresql", "postgres"))


def _psycopg_dsn() -> str:
    url = settings.database_url
    return (
        url.replace("postgresql+psycopg://", "postgresql://", 1)
        .replace("postgres+psycopg://", "postgres://", 1)
        .replace("postgresql+psycopg2://", "postgresql://", 1)
    )


def _vector_literal(embedding: list[float]) -> str:
    return "[" + ",".join(str(float(x)) for x in embedding) + "]"


def _ensure_schema() -> None:
    global _schema_ready
    if _schema_ready:
        return
    with _schema_lock:
        if _schema_ready:
            return
        try:
            with psycopg.connect(_psycopg_dsn()) as conn:
                with conn.cursor() as cur:
                    cur.execute("CREATE EXTENSION IF NOT EXISTS vector")
        except psycopg.Error:
            pass
        with psycopg.connect(_psycopg_dsn()) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    CREATE TABLE IF NOT EXISTS contexthub_chunks (
                        collection TEXT NOT NULL,
                        id TEXT NOT NULL,
                        text TEXT NOT NULL,
                        embedding vector(384) NOT NULL,
                        metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
                        PRIMARY KEY (collection, id)
                    )
                    """
                )
                cur.execute(
                    """
                    CREATE INDEX IF NOT EXISTS ix_contexthub_chunks_meta
                    ON contexthub_chunks (collection, (metadata->>'document_id'), (metadata->>'repo_id'))
                    """
                )
        try:
            with psycopg.connect(_psycopg_dsn()) as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        CREATE INDEX IF NOT EXISTS ix_contexthub_chunks_embedding
                        ON contexthub_chunks USING hnsw (embedding vector_cosine_ops)
                        """
                    )
        except psycopg.Error:
            pass
        _schema_ready = True


def _where_clauses(where: Optional[dict[str, Any]]) -> tuple[list[str], list[Any]]:
    clauses: list[str] = []
    params: list[Any] = []
    for key, value in (where or {}).items():
        if value is None:
            continue
        clauses.append("(metadata->>%s) = %s")
        params.extend([key, str(value)])
    return clauses, params


class PgVectorCollection:
    def __init__(self, name: str) -> None:
        self.name = name

    def _filter_sql(self, where: Optional[dict[str, Any]]) -> tuple[str, list[Any]]:
        clauses, params = _where_clauses(where)
        sql = "collection = %s"
        values: list[Any] = [self.name]
        for clause in clauses:
            sql += f" AND {clause}"
        values.extend(params)
        return sql, values

    def upsert(
        self,
        ids: list[str],
        embeddings: list[list[float]],
        documents: list[str],
        metadatas: Optional[list[dict[str, Any]]] = None,
    ) -> None:
        if not ids:
            return
        _ensure_schema()
        rows = [
            (
                self.name,
                chunk_id,
                documents[i],
                _vector_literal(embeddings[i]),
                json.dumps((metadatas or [])[i] if metadatas else {}),
            )
            for i, chunk_id in enumerate(ids)
        ]
        query = """
            INSERT INTO contexthub_chunks (collection, id, text, embedding, metadata)
            VALUES (%s, %s, %s, %s::vector, %s::jsonb)
            ON CONFLICT (collection, id) DO UPDATE SET
                text = EXCLUDED.text,
                embedding = EXCLUDED.embedding,
                metadata = EXCLUDED.metadata
        """
        with psycopg.connect(_psycopg_dsn()) as conn:
            with conn.cursor() as cur:
                cur.executemany(query, rows)

    def query(
        self,
        query_embeddings: list[list[float]],
        n_results: int,
        where: Optional[dict[str, Any]] = None,
        include: Optional[list[str]] = None,
    ) -> dict[str, list[list[Any]]]:
        _ensure_schema()
        if not query_embeddings:
            return {"ids": [], "documents": [], "metadatas": [], "distances": []}
        vector = _vector_literal(query_embeddings[0])
        filter_sql, params = self._filter_sql(where)
        sql = f"""
            SELECT id, text, metadata, embedding <=> %s::vector AS distance
            FROM contexthub_chunks
            WHERE {filter_sql}
            ORDER BY embedding <=> %s::vector
            LIMIT %s
        """
        with psycopg.connect(_psycopg_dsn()) as conn:
            with conn.cursor() as cur:
                cur.execute(sql, [vector, *params, vector, n_results])
                rows = cur.fetchall()
        return {
            "ids": [[row[0] for row in rows]],
            "documents": [[row[1] for row in rows]],
            "metadatas": [[row[2] for row in rows]],
            "distances": [[float(row[3]) for row in rows]],
        }

    def get(
        self,
        where: Optional[dict[str, Any]] = None,
        include: Optional[list[str]] = None,
    ) -> dict[str, list[Any]]:
        _ensure_schema()
        filter_sql, params = self._filter_sql(where)
        sql = f"SELECT id, text, metadata FROM contexthub_chunks WHERE {filter_sql}"
        with psycopg.connect(_psycopg_dsn()) as conn:
            with conn.cursor() as cur:
                cur.execute(sql, params)
                rows = cur.fetchall()
        return {
            "ids": [row[0] for row in rows],
            "documents": [row[1] for row in rows],
            "metadatas": [row[2] for row in rows],
        }

    def count(self) -> int:
        _ensure_schema()
        with psycopg.connect(_psycopg_dsn()) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT COUNT(*) FROM contexthub_chunks WHERE collection = %s",
                    (self.name,),
                )
                return int(cur.fetchone()[0])

    def delete(self, where: Optional[dict[str, Any]] = None) -> None:
        _ensure_schema()
        filter_sql, params = self._filter_sql(where)
        with psycopg.connect(_psycopg_dsn()) as conn:
            with conn.cursor() as cur:
                cur.execute(f"DELETE FROM contexthub_chunks WHERE {filter_sql}", params)


class PgVectorClient:
    def __init__(self) -> None:
        if not _is_postgres_url(settings.database_url):
            raise ValueError("PgVectorClient requires a PostgreSQL DATABASE_URL.")
        _ensure_schema()
        self._collections: dict[str, PgVectorCollection] = {}

    def get_or_create_collection(
        self,
        name: str,
        metadata: Optional[dict[str, Any]] = None,
    ) -> PgVectorCollection:
        if name not in self._collections:
            self._collections[name] = PgVectorCollection(name)
        return self._collections[name]

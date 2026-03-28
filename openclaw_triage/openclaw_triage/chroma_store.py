from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

try:
    import sqlite3  # noqa: F401
except ModuleNotFoundError:  # pragma: no cover - environment dependent
    import pysqlite3 as sqlite3  # type: ignore

    sys.modules["sqlite3"] = sqlite3


class ChromaStore:
    def __init__(self, *, db_dir: Path, collection_name: str) -> None:
        self.db_dir = db_dir
        self.collection_name = collection_name
        self._collection = None

    def _get_collection(self):
        if self._collection is not None:
            return self._collection
        try:
            import chromadb
        except ModuleNotFoundError as exc:  # pragma: no cover - depends on local env
            raise SystemExit("chromadb is required for live triage. Install it in the current environment.") from exc
        self.db_dir.mkdir(parents=True, exist_ok=True)
        client = chromadb.PersistentClient(path=str(self.db_dir))
        self._collection = client.get_or_create_collection(
            name=self.collection_name,
            metadata={"hnsw:space": "cosine"},
        )
        return self._collection

    def upsert(
        self,
        *,
        document_id: str,
        document: str,
        metadata: dict[str, Any],
        embedding: list[float],
    ) -> None:
        collection = self._get_collection()
        collection.upsert(
            ids=[document_id],
            documents=[document],
            metadatas=[metadata],
            embeddings=[embedding],
        )

    def query(self, *, embedding: list[float], n_results: int) -> list[dict[str, Any]]:
        collection = self._get_collection()
        result = collection.query(query_embeddings=[embedding], n_results=n_results)
        ids = result.get("ids", [[]])[0]
        documents = result.get("documents", [[]])[0]
        metadatas = result.get("metadatas", [[]])[0]
        distances = result.get("distances", [[]])[0]
        matches: list[dict[str, Any]] = []
        for index, document_id in enumerate(ids):
            matches.append(
                {
                    "id": document_id,
                    "document": documents[index] if index < len(documents) else "",
                    "metadata": metadatas[index] if index < len(metadatas) else {},
                    "distance": distances[index] if index < len(distances) else None,
                }
            )
        return matches

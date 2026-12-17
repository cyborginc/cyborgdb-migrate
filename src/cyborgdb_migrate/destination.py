from __future__ import annotations

import logging
from typing import Any

import numpy as np
from cyborgdb import Client

from cyborgdb_migrate.models import VectorRecord
from cyborgdb_migrate.version_check import verify_server_version

logger = logging.getLogger(__name__)

# Distance metrics CyborgDB supports. Source connectors can report others
# (e.g. "dotproduct" from Milvus IP / Qdrant Dot / Weaviate dot), which must
# be rejected before index creation — the server has no inner-product support.
SUPPORTED_METRICS = ("cosine", "euclidean", "squared_euclidean")


def unsupported_metric_message(metric: str) -> str:
    return (
        f"CyborgDB does not support the '{metric}' distance metric. "
        f"Supported metrics: {', '.join(SUPPORTED_METRICS)}."
    )


class CyborgDestination:
    """Wraps CyborgDB operations for the migration tool."""

    def __init__(self) -> None:
        self._client = None
        self._index = None
        self._index_name: str | None = None

    def connect(self, host: str, api_key: str) -> None:
        """Connect and verify health.

        Verifies the server's minor version matches migrate's supported
        range before opening an authenticated session — fail fast on
        version mismatch rather than letting a stale migrate quietly
        produce a wrong-shape destination index.
        """

        self._host = host
        self._api_key = api_key
        verify_server_version(host)
        self._client = Client(base_url=host, api_key=api_key)
        self._client.get_health()
        logger.info("Connected to CyborgDB at %s", host)

    def list_indexes(self) -> list[str]:
        """List existing index names."""
        if self._client is None:
            raise RuntimeError("Not connected — call connect() first")
        return self._client.list_collections()

    def create_index(
        self,
        name: str,
        dimension: int,
        index_key: bytes | None = None,
        kms_name: str | None = None,
        metric: str | None = None,
        embedding_model: str | None = None,
        storage_precision: str | None = None,
        metadata_schema: dict[str, dict[str, bool]] | None = None,
        text_fields: list[str] | None = None,
        bm25_k1: float | None = None,
        bm25_b: float | None = None,
    ) -> None:
        """Create a new encrypted DiskIVF index.

        Provide exactly one of ``index_key`` or ``kms_name``.

        ``metadata_schema``, ``text_fields``, and the BM25 tuning parameters
        are fixed at create time and immutable, so they must be supplied here
        for BM25 / full-text search to ever work on the migrated index.
        """
        if self._client is None:
            raise RuntimeError("Not connected — call connect() first")
        if index_key is None and kms_name is None:
            raise ValueError("create_index requires index_key or kms_name")
        if metric and metric not in SUPPORTED_METRICS:
            raise ValueError(unsupported_metric_message(metric))

        kwargs: dict[str, Any] = {
            "collection_name": name,
            "dimension": dimension,
        }
        if index_key is not None:
            kwargs["encryption_key"] = index_key
        if kms_name is not None:
            kwargs["kms_name"] = kms_name
        if metric:
            kwargs["metric"] = metric
        if embedding_model:
            kwargs["embedding_model"] = embedding_model
        if storage_precision:
            kwargs["storage_precision"] = storage_precision
        if metadata_schema:
            kwargs["metadata_schema"] = metadata_schema
        if text_fields:
            kwargs["text_fields"] = text_fields
        if bm25_k1 is not None:
            kwargs["bm25_k1"] = bm25_k1
        if bm25_b is not None:
            kwargs["bm25_b"] = bm25_b

        self._index = self._client.create_collection(**kwargs)
        self._index_name = name
        logger.info("Created index '%s' (dim=%d)", name, dimension)

    def load_index(self, name: str, index_key: bytes | None = None) -> None:
        """Load an existing index. ``index_key`` is required for non-KMS indexes."""
        if self._client is None:
            raise RuntimeError("Not connected — call connect() first")
        kwargs: dict[str, Any] = {"collection_name": name}
        if index_key is not None:
            kwargs["encryption_key"] = index_key
        self._index = self._client.load_collection(**kwargs)
        self._index_name = name
        logger.info("Loaded index '%s'", name)

    def get_index_dimension(self) -> int | None:
        """Return the dimension of the loaded index, or None if unavailable.

        The SDK reports 0 for an index whose dimension isn't set yet
        (created without an explicit dimension, nothing upserted) — treat
        that as unavailable rather than a real dimension.
        """
        if self._index is None:
            return None
        try:
            return self._index.dimension or None
        except Exception:
            logger.debug("Failed to read index dimension", exc_info=True)
            return None

    def upsert_batch(self, records: list[VectorRecord]) -> int:
        """Upsert a batch of records. Returns upserted count."""
        if not records:
            return 0
        if self._index is None:
            raise RuntimeError("No index loaded — call create_index() or load_index() first")

        items: list[dict[str, Any]] = []
        for r in records:
            item: dict[str, Any] = {
                "id": r.id,
                "vector": np.array(r.vector, dtype=np.float32),
            }
            if r.metadata:
                item["metadata"] = r.metadata
            if r.contents is not None:
                item["document"] = r.contents
            items.append(item)

        self._index.upsert(items)
        return len(records)

    def get_count(self) -> int:
        """Get total vector count in the loaded index."""
        if self._index is None:
            raise RuntimeError("No index loaded — call create_index() or load_index() first")
        return len(self._index.list_ids())

    def fetch_by_ids(self, ids: list[str]) -> list[VectorRecord]:
        """Fetch vectors by ID for spot-check verification."""
        if self._index is None:
            raise RuntimeError("No index loaded — call create_index() or load_index() first")
        results = self._index.get(ids=ids, include=["vector", "document", "metadata"])
        records = []
        for item in results:
            records.append(
                VectorRecord(
                    id=item["id"],
                    vector=item.get("vector", []),
                    metadata=item.get("metadata") or {},
                    contents=item.get("document"),
                )
            )
        return records

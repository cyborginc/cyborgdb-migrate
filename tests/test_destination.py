from unittest.mock import MagicMock, patch

import numpy as np
import pytest

from cyborgdb_migrate.destination import CyborgDestination
from cyborgdb_migrate.models import VectorRecord


class TestCyborgDestinationNotConnected:
    """Verify RuntimeError when methods are called before connect()."""

    def test_list_indexes_not_connected(self):
        dest = CyborgDestination()
        with pytest.raises(RuntimeError, match="Not connected"):
            dest.list_indexes()

    def test_create_index_not_connected(self):
        dest = CyborgDestination()
        with pytest.raises(RuntimeError, match="Not connected"):
            dest.create_index("idx", 128, index_key=b"k" * 32)

    def test_load_index_not_connected(self):
        dest = CyborgDestination()
        with pytest.raises(RuntimeError, match="Not connected"):
            dest.load_index("idx", b"k" * 32)

    def test_upsert_batch_no_index(self):
        dest = CyborgDestination()
        rec = VectorRecord(id="v1", vector=[0.1])
        with pytest.raises(RuntimeError, match="No index loaded"):
            dest.upsert_batch([rec])

    def test_get_count_no_index(self):
        dest = CyborgDestination()
        with pytest.raises(RuntimeError, match="No index loaded"):
            dest.get_count()

    def test_fetch_by_ids_no_index(self):
        dest = CyborgDestination()
        with pytest.raises(RuntimeError, match="No index loaded"):
            dest.fetch_by_ids(["v1"])

    def test_get_index_dimension_no_index(self):
        dest = CyborgDestination()
        assert dest.get_index_dimension() is None


class TestCyborgDestination:
    def _make_dest(self):
        dest = CyborgDestination()
        dest._client = MagicMock()
        dest._index = MagicMock()
        dest._index_name = "test-index"
        return dest

    @patch("cyborgdb_migrate.destination.verify_server_version")
    @patch("cyborgdb_migrate.destination.Client")
    def test_connect(self, mock_client_cls, mock_verify):
        mock_client = MagicMock()
        mock_client_cls.return_value = mock_client

        dest = CyborgDestination()
        dest.connect("http://localhost:8000", "api-key")

        mock_verify.assert_called_once_with("http://localhost:8000")
        mock_client_cls.assert_called_once_with(base_url="http://localhost:8000", api_key="api-key")
        mock_client.get_health.assert_called_once()

    @patch("cyborgdb_migrate.destination.verify_server_version")
    @patch("cyborgdb_migrate.destination.Client")
    def test_connect_aborts_on_version_mismatch(self, mock_client_cls, mock_verify):
        from cyborgdb_migrate.version_check import VersionMismatch

        mock_verify.side_effect = VersionMismatch(
            server_version="0.17.0", migrate_version="0.16.2"
        )

        dest = CyborgDestination()
        with pytest.raises(VersionMismatch):
            dest.connect("http://localhost:8000", "api-key")

        # Client must not be created when the version check fails.
        mock_client_cls.assert_not_called()

    def test_list_indexes(self):
        dest = self._make_dest()
        dest._client.list_collections.return_value = ["idx1", "idx2"]
        assert dest.list_indexes() == ["idx1", "idx2"]

    def test_create_index_with_key(self):
        dest = self._make_dest()
        mock_index = MagicMock()
        dest._client.create_collection.return_value = mock_index

        dest.create_index("my-idx", 768, index_key=b"k" * 32)

        dest._client.create_collection.assert_called_once_with(
            collection_name="my-idx",
            dimension=768,
            encryption_key=b"k" * 32,
        )
        assert dest._index == mock_index

    def test_create_index_with_kms(self):
        dest = self._make_dest()
        dest._client.create_collection.return_value = MagicMock()

        dest.create_index("my-idx", 1536, kms_name="aws-kms")

        dest._client.create_collection.assert_called_once_with(
            collection_name="my-idx",
            dimension=1536,
            kms_name="aws-kms",
        )

    def test_create_index_requires_key_or_kms(self):
        dest = self._make_dest()
        with pytest.raises(ValueError, match="requires index_key or kms_name"):
            dest.create_index("my-idx", 128)

    def test_create_index_rejects_unsupported_metric(self):
        dest = self._make_dest()
        with pytest.raises(ValueError, match="does not support the 'dotproduct'"):
            dest.create_index("my-idx", 128, index_key=b"k" * 32, metric="dotproduct")
        dest._client.create_collection.assert_not_called()

    def test_create_index_rejects_unknown_metric(self):
        dest = self._make_dest()
        with pytest.raises(
            ValueError, match="Supported metrics: cosine, euclidean, squared_euclidean"
        ):
            dest.create_index("my-idx", 128, index_key=b"k" * 32, metric="manhattan")

    @pytest.mark.parametrize("metric", ["cosine", "euclidean", "squared_euclidean"])
    def test_create_index_accepts_supported_metrics(self, metric):
        dest = self._make_dest()
        dest._client.create_collection.return_value = MagicMock()

        dest.create_index("my-idx", 128, index_key=b"k" * 32, metric=metric)

        assert dest._client.create_collection.call_args[1]["metric"] == metric

    def test_create_index_with_optional_args(self):
        dest = self._make_dest()
        dest._client.create_collection.return_value = MagicMock()

        dest.create_index(
            "my-idx",
            128,
            index_key=b"k" * 32,
            metric="cosine",
            embedding_model="text-embedding-3-small",
            storage_precision="fp16",
        )

        call_kwargs = dest._client.create_collection.call_args[1]
        assert call_kwargs["metric"] == "cosine"
        assert call_kwargs["embedding_model"] == "text-embedding-3-small"
        assert call_kwargs["storage_precision"] == "fp16"

    def test_load_index(self):
        dest = self._make_dest()
        mock_index = MagicMock()
        dest._client.load_collection.return_value = mock_index

        dest.load_index("existing", b"key" * 11)

        dest._client.load_collection.assert_called_once_with(
            collection_name="existing", encryption_key=b"key" * 11
        )
        assert dest._index == mock_index

    def test_load_index_without_key(self):
        """KMS-backed indexes can be loaded without an index_key."""
        dest = self._make_dest()
        dest._client.load_collection.return_value = MagicMock()

        dest.load_index("existing")

        dest._client.load_collection.assert_called_once_with(collection_name="existing")

    def test_upsert_batch(self):
        dest = self._make_dest()
        records = [
            VectorRecord(id="v1", vector=[0.1, 0.2], metadata={"k": "v"}),
            VectorRecord(id="v2", vector=[0.3, 0.4]),
        ]
        count = dest.upsert_batch(records)

        assert count == 2
        dest._index.upsert.assert_called_once()
        items = dest._index.upsert.call_args[0][0]
        assert items[0]["id"] == "v1"
        assert items[1]["id"] == "v2"
        expected_0 = np.array([0.1, 0.2], dtype=np.float32)
        expected_1 = np.array([0.3, 0.4], dtype=np.float32)
        np.testing.assert_array_almost_equal(items[0]["vector"], expected_0)
        np.testing.assert_array_almost_equal(items[1]["vector"], expected_1)
        assert items[0]["metadata"] == {"k": "v"}
        assert "metadata" not in items[1]

    def test_upsert_batch_empty(self):
        dest = self._make_dest()
        assert dest.upsert_batch([]) == 0
        dest._index.upsert.assert_not_called()

    def test_upsert_batch_with_contents(self):
        dest = self._make_dest()
        records = [
            VectorRecord(id="v1", vector=[0.1], contents="hello"),
            VectorRecord(id="v2", vector=[0.2], contents=None),
        ]
        dest.upsert_batch(records)

        items = dest._index.upsert.call_args[0][0]
        assert items[0]["document"] == "hello"
        assert "document" not in items[1]

    def test_get_count(self):
        dest = self._make_dest()
        dest._index.list_ids.return_value = ["a", "b", "c"]
        assert dest.get_count() == 3

    def test_fetch_by_ids(self):
        dest = self._make_dest()
        dest._index.get.return_value = [
            {"id": "v1", "vector": [0.1, 0.2], "metadata": {"k": "v"}, "document": "txt"},
            {"id": "v2", "vector": [0.3, 0.4], "metadata": {}, "document": None},
        ]
        records = dest.fetch_by_ids(["v1", "v2"])
        assert len(records) == 2
        assert records[0].id == "v1"
        assert records[0].vector == [0.1, 0.2]
        assert records[0].metadata == {"k": "v"}
        assert records[0].contents == "txt"
        assert records[1].contents is None
        dest._index.get.assert_called_once_with(
            ids=["v1", "v2"], include=["vector", "document", "metadata"]
        )

    def test_get_index_dimension(self):
        dest = self._make_dest()
        dest._index.dimension = 768
        assert dest.get_index_dimension() == 768

    def test_get_index_dimension_unset(self):
        dest = self._make_dest()
        dest._index.dimension = 0
        assert dest.get_index_dimension() is None

    def test_get_index_dimension_error(self):
        dest = self._make_dest()
        type(dest._index).dimension = property(lambda self: (_ for _ in ()).throw(RuntimeError))
        assert dest.get_index_dimension() is None


class TestCyborgDestinationBm25Passthrough:
    def _make_dest(self):
        dest = CyborgDestination()
        dest._client = MagicMock()
        dest._index = MagicMock()
        dest._index_name = "test-index"
        return dest

    def test_create_index_passes_bm25_and_schema(self):
        dest = self._make_dest()
        dest._client.create_collection.return_value = MagicMock()

        schema = {"title": {"filterable": True, "pattern": True}}
        dest.create_index(
            "my-idx",
            128,
            index_key=b"k" * 32,
            metadata_schema=schema,
            text_fields=["title", "body"],
            bm25_k1=1.4,
            bm25_b=0.6,
        )

        call_kwargs = dest._client.create_collection.call_args[1]
        assert call_kwargs["metadata_schema"] == schema
        assert call_kwargs["text_fields"] == ["title", "body"]
        assert call_kwargs["bm25_k1"] == 1.4
        assert call_kwargs["bm25_b"] == 0.6

    def test_create_index_omits_unset_bm25_args(self):
        dest = self._make_dest()
        dest._client.create_collection.return_value = MagicMock()

        dest.create_index("my-idx", 128, index_key=b"k" * 32)

        call_kwargs = dest._client.create_collection.call_args[1]
        for key in ("metadata_schema", "text_fields", "bm25_k1", "bm25_b"):
            assert key not in call_kwargs

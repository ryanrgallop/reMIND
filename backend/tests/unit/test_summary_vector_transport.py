from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from pinecone.openapi_support import Configuration

from database import summary_vector_transport as svt


class _FakeRetryOptions:
    def __init__(self, attempts: int = 1) -> None:
        self.attempts = attempts


def test_summary_vector_index_allows_single_label_docker_host(monkeypatch) -> None:
    fake_client = MagicMock()
    fake_client._api_client.rest_client._retry_client._retry_options = _FakeRetryOptions(attempts=3)
    fake_client._api_client.rest_client._retry_client.request = MagicMock()
    fake_client.query = AsyncMock(return_value={"matches": [{"id": "m1", "score": 0.9}]})

    async_cm = MagicMock()
    async_cm.__aenter__ = AsyncMock(return_value=fake_client)
    async_cm.__aexit__ = AsyncMock(return_value=False)

    captured_hosts: list[str] = []

    def fake_index_asyncio(*, host: str, **_kwargs):
        captured_hosts.append(host)
        return async_cm

    import pinecone.db_data as db_data

    monkeypatch.setattr(db_data, "_IndexAsyncio", fake_index_asyncio)

    fake_index = SimpleNamespace(
        _openapi_config=Configuration(),
        _config=SimpleNamespace(api_key="local", host="http://omi-backend:8090"),
    )
    res = svt.SummaryVectorIndex(fake_index).query(_request_timeout=5.0, vector=[0.0, 1.0], top_k=2, namespace="ns2")
    assert res == {"matches": [{"id": "m1", "score": 0.9}]}
    assert captured_hosts == ["http://omi-backend:8090"]

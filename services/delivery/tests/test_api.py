from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

from delivery.api import create_app
from delivery.config import Config
from delivery.contract import signed_headers
from delivery.store import Store


@pytest.fixture
def client(config: Config, store: Store) -> Iterator[TestClient]:
    with TestClient(create_app(config)) as c:
        yield c


def post(client: TestClient, doc: Any, secret: str = "test-secret") -> Any:
    body = json.dumps(doc).encode()
    headers = signed_headers(secret, body)
    return client.post("/v1/deliveries", content=body, headers=headers)


def test_accept_is_idempotent(
    client: TestClient, store: Store, example: dict[str, Any]
) -> None:
    assert post(client, example).status_code == 202
    assert post(client, example).status_code == 200
    assert store.stats()["pending"] == 1


def test_it_requires_signature(
    client: TestClient, store: Store, example: dict[str, Any]
) -> None:
    assert post(client, example, secret="wrong").status_code == 401
    assert client.post("/v1/deliveries", json=example).status_code == 401
    assert store.stats()["pending"] == 0


def test_validation_error_does_not_leak_credentials(
    client: TestClient, example: dict[str, Any]
) -> None:
    example["request"]["method"] = "delete"
    r = post(client, example)
    assert r.status_code == 422
    assert r.text == "Invalid fields: request.method"


def test_it_rejects_huge_body(client: TestClient) -> None:
    assert post(client, "x" * 1_000_001).status_code == 413


def test_health_and_metrics(
    client: TestClient, example: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    post(client, example)
    assert client.get("/healthz").status_code == 200
    assert client.get("/readyz").status_code == 200
    assert 'delivery_count{state="pending"} 1' in client.get("/metrics").text

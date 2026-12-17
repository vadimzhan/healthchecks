from __future__ import annotations

import json
import os
import threading
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from delivery.config import Config
from delivery.contract import DeliveryRequested
from delivery.store import Store
from delivery.worker import Worker

CONTRACTS = Path(__file__).parents[3] / "contracts"
DSN = os.getenv("TEST_DSN", "dbname=delivery_test")


class Receiver:
    """A real HTTP server that plays both the receiver and the monolith."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict[str, str], bytes]] = []
        self.answers: list[tuple[int, bytes]] = []  # then always 200
        receiver = self

        class Handler(BaseHTTPRequestHandler):
            def handle_any(self) -> None:
                size = int(self.headers.get("Content-Length", 0))
                body = self.rfile.read(size)
                headers = {k.lower(): v for k, v in self.headers.items()}
                receiver.calls.append((self.command, self.path, headers, body))
                code, answer = 200, b""
                if receiver.answers and not self.path.startswith("/result"):
                    code, answer = receiver.answers.pop(0)
                self.send_response(code)
                self.send_header("Content-Length", str(len(answer)))
                self.end_headers()
                self.wfile.write(answer)

            do_GET = do_POST = do_PUT = handle_any

            def log_message(self, *args: Any) -> None:
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()


@pytest.fixture
def receiver() -> Iterator[Receiver]:
    r = Receiver()
    yield r
    r.server.shutdown()
    r.server.server_close()


@pytest.fixture
def config() -> Config:
    return Config(
        dsn=DSN,
        secret="test-secret",
        allow_private_ips=True,
        timeout=2,
        lease=3,
        max_attempts=3,
        backoff_base=0.0,
    )


@pytest.fixture
def store(config: Config) -> Iterator[Store]:
    s = Store(config.dsn)
    s.migrate()
    s._run("TRUNCATE delivery")
    yield s
    s.close()


@pytest.fixture
def worker(config: Config, store: Store) -> Iterator[Worker]:
    w = Worker(config, store)
    yield w
    w.executor.shutdown(wait=True)


@pytest.fixture
def example() -> dict[str, Any]:
    path = CONTRACTS / "delivery-request.v1.example.json"
    return json.loads(path.read_text())  # type: ignore


@pytest.fixture
def make_event(
    receiver: Receiver, example: dict[str, Any]
) -> Callable[..., DeliveryRequested]:
    def make(**kwargs: Any) -> DeliveryRequested:
        id = str(uuid4())
        doc = {**example, "id": id, "ordering_key": id}
        doc["request"] = {**example["request"], "url": receiver.url + "/hook"}
        doc["callback_url"] = receiver.url + "/result"
        return DeliveryRequested.model_validate({**doc, **kwargs})

    return make

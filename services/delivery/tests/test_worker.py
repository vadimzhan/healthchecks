from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable
from dataclasses import replace
from typing import Any

import pytest
from conftest import Receiver

from delivery.cli import main as cli
from delivery.config import Config
from delivery.contract import DeliveryRequested, verify
from delivery.store import Store
from delivery.worker import Worker

MakeEvent = Callable[..., DeliveryRequested]


def step(worker: Worker) -> int:
    """Claim one batch and wait until all attempts finish."""

    n = worker.send_batch()
    for _ in range(worker.config.concurrency):
        worker.seats.acquire()
    for _ in range(worker.config.concurrency):
        worker.seats.release()
    return n


def hooks(receiver: Receiver) -> list[Any]:
    return [c for c in receiver.calls if c[1] == "/hook"]


def test_it_delivers_and_reports(
    worker: Worker, store: Store, receiver: Receiver, make_event: MakeEvent
) -> None:
    event = make_event()
    assert store.accept(event)
    assert step(worker) == 1
    assert worker.report_batch() == 1

    method, _, headers, body = receiver.calls[0]
    assert (method, body) == ("POST", b"Nightly backup is down")
    assert headers["x-token"] == "example-token"
    assert headers["user-agent"] == "healthchecks.io"
    assert headers["idempotency-key"] == str(event.id)

    _, path, headers, body = receiver.calls[1]
    assert path == "/result"
    ts, signature = headers["x-delivery-timestamp"], headers["x-delivery-signature"]
    assert verify("test-secret", ts, signature, body)
    assert json.loads(body)["outcome"] == "delivered"

    # The outcome is reported once, and the credentials are erased
    assert worker.report_batch() == 0
    assert store._all("SELECT event FROM delivery") == [{"event": None}]


def test_duplicate_event_is_sent_once(
    worker: Worker, store: Store, receiver: Receiver, make_event: MakeEvent
) -> None:
    event = make_event()
    assert store.accept(event) is True
    assert store.accept(event) is False
    step(worker)
    assert store.accept(event) is False
    assert step(worker) == 0
    assert len(hooks(receiver)) == 1


def test_it_retries_after_failure(
    worker: Worker, store: Store, receiver: Receiver, make_event: MakeEvent
) -> None:
    receiver.answers = [(503, b""), (500, b"")]
    store.accept(make_event())
    assert [step(worker) for _ in range(4)] == [1, 1, 1, 0]
    assert store.stats()["delivered"] == 1


def test_retry_waits_for_backoff(
    config: Config, store: Store, receiver: Receiver, make_event: MakeEvent
) -> None:
    worker = Worker(replace(config, backoff_base=60), store)
    receiver.answers = [(503, b"")]
    store.accept(make_event())
    assert [step(worker), step(worker)] == [1, 0]
    assert store.stats()["pending"] == 1


def test_dead_letter_and_replay(
    worker: Worker,
    store: Store,
    config: Config,
    receiver: Receiver,
    make_event: MakeEvent,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("DELIVERY_DSN", config.dsn)
    monkeypatch.setenv("DELIVERY_SECRET", "s")
    receiver.answers = [(500, b"")] * 3
    event = make_event()
    store.accept(event)
    assert [step(worker) for _ in range(4)] == [1, 1, 1, 0]
    assert store.stats()["dead"] == 1
    worker.report_batch()
    report = json.loads(receiver.calls[-1][3])
    assert report["outcome"] == "dead"
    assert report["error"] == "Received status code 500"

    assert cli(["dead"]) == 0
    assert str(event.id) in capsys.readouterr().out
    assert cli(["replay", str(event.id)]) == 0
    assert cli(["replay", str(event.id)]) == 1
    step(worker)
    worker.report_batch()
    assert json.loads(receiver.calls[-1][3])["outcome"] == "delivered"
    assert cli(["stats"]) == 0
    assert cli(["prune", "0"]) == 0
    assert "deleted 1" in capsys.readouterr().out
    assert cli([]) == 2


def test_permanent_failure_is_not_retried(
    worker: Worker, store: Store, receiver: Receiver, make_event: MakeEvent
) -> None:
    receiver.answers = [(404, b"")]
    store.accept(make_event())
    assert [step(worker), step(worker)] == [1, 0]
    worker.report_batch()
    assert json.loads(receiver.calls[-1][3])["permanent"] is True


def expire_leases(store: Store) -> None:
    store._run("UPDATE delivery SET lease_until = now() - interval '1 second'")


def test_lease_of_dead_worker_is_taken_over(
    worker: Worker, store: Store, receiver: Receiver, make_event: MakeEvent
) -> None:
    store.accept(make_event())
    lost = store.claim(1, 60, 3)  # this worker "dies" here
    assert len(lost) == 1
    assert step(worker) == 0  # the lease is still valid

    expire_leases(store)
    assert step(worker) == 1
    assert store.stats()["delivered"] == 1

    # The first worker was only slow, and comes back. Its result is ignored.
    assert not store.schedule_retry(lost[0]["id"], lost[0]["attempts"], "late", 0)
    assert store.stats()["delivered"] == 1


def test_message_that_kills_workers_becomes_dead_letter(
    store: Store, make_event: MakeEvent
) -> None:
    store.accept(make_event())
    for _ in range(3):
        assert len(store.claim(1, 60, 3)) == 1
        expire_leases(store)
    assert store.claim(1, 60, 3) == []
    assert store.stats()["dead"] == 1


def test_parallel_claims_do_not_overlap(store: Store, make_event: MakeEvent) -> None:
    for _ in range(40):
        store.accept(make_event())

    claimed: list[Any] = []

    def claim() -> None:
        for _ in range(4):
            claimed.extend(row["id"] for row in store.claim(5, 60, 3))

    threads = [threading.Thread(target=claim) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(claimed) == len(set(claimed)) == 40


def test_up_waits_for_retried_down(
    worker: Worker, store: Store, receiver: Receiver, make_event: MakeEvent
) -> None:
    receiver.answers = [(503, b"")]
    key = {"ordering_key": "check:channel"}
    down = make_event(**key, sequence=1, status="down")
    up = make_event(**key, sequence=2, status="up")
    store.accept(down)
    store.accept(up)
    for _ in range(3):
        step(worker)
    ids = [c[2]["idempotency-key"] for c in hooks(receiver)]
    assert ids == [str(down.id), str(down.id), str(up.id)]


def test_unreachable_monolith_is_retried(
    worker: Worker, store: Store, make_event: MakeEvent
) -> None:
    store.accept(make_event(callback_url="http://127.0.0.1:1/result"))
    step(worker)
    assert worker.report_batch() == 1
    assert store._all("SELECT reported_at FROM delivery") == [{"reported_at": None}]
    store._run("UPDATE delivery SET next_report_at = now()")
    assert worker.report_batch() == 1


def test_main_loop(
    worker: Worker, store: Store, receiver: Receiver, make_event: MakeEvent
) -> None:
    thread = threading.Thread(target=worker.run)
    thread.start()
    store.accept(make_event())
    deadline = time.monotonic() + 10
    while len(receiver.calls) < 2 and time.monotonic() < deadline:
        time.sleep(0.05)
    worker.stop.set()
    thread.join(timeout=10)
    assert not thread.is_alive()
    assert [c[1] for c in receiver.calls] == ["/hook", "/result"]

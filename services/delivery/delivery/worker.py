"""The worker: claims deliveries, sends them, reports outcomes to the monolith.

Any number of workers can run at once. Run with: python -m delivery.worker

"""

from __future__ import annotations

import json
import logging
import signal
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from delivery import policy
from delivery.config import Config, from_env
from delivery.contract import DeliveryRequested, signed_headers
from delivery.sender import SendError, send
from delivery.store import Row, Store

logger = logging.getLogger("delivery")


class Worker:
    def __init__(self, config: Config, store: Store) -> None:
        self.config = config
        self.store = store
        self.stop = threading.Event()
        self.seats = threading.Semaphore(config.concurrency)
        self.executor = ThreadPoolExecutor(config.concurrency)

    # ---- sending

    def attempt(self, row: Row) -> None:
        """Make one attempt, and save what came out of it."""

        config = self.config
        event = DeliveryRequested.model_validate(row["event"])
        id, n = event.id, row["attempts"]
        req = event.request
        # If we die after the receiver got the message but before we save the result,
        # it will be sent again. This header lets the receiver notice that.
        headers = {**req.headers, "Idempotency-Key": str(id)}

        try:
            status, response_body = send(
                req.method,
                req.url,
                headers,
                None if req.body is None else req.body.encode(),
                timeout=config.timeout,
                allow_private_ips=config.allow_private_ips,
            )
            verdict = policy.classify(status, response_body, event.permanent_failures)
            error = f"Received status code {status}"
        except SendError as e:
            verdict, error = policy.Verdict.RETRY, str(e)

        if verdict == policy.Verdict.DELIVERED:
            self.store.mark_delivered(id, n)
        elif verdict == policy.Verdict.PERMANENT or n >= config.max_attempts:
            permanent = verdict == policy.Verdict.PERMANENT
            self.store.mark_dead(id, n, error, permanent)
            logger.warning("%s dead after %d attempts: %s", id, n, error)
        else:
            delay = policy.backoff(n, config.backoff_base, config.backoff_cap)
            self.store.schedule_retry(id, n, error, delay)
            logger.info("%s attempt %d failed: %s", id, n, error)

    def _attempt_and_release(self, row: Row) -> None:
        try:
            self.attempt(row)
        except Exception:
            # Do nothing: the lease will run out and the delivery will be claimed again
            logger.exception("Unexpected error, delivery %s", row["id"])
        finally:
            self.seats.release()

    def send_batch(self) -> int:
        """Claim as many deliveries as we have free seats."""

        free = 0
        while free < self.config.concurrency and self.seats.acquire(blocking=False):
            free += 1
        rows: list[Row] = []
        try:
            if free:
                rows = self.store.claim(
                    free, self.config.lease, self.config.max_attempts
                )
        finally:
            for _ in range(free - len(rows)):
                self.seats.release()

        for row in rows:
            self.executor.submit(self._attempt_and_release, row)
        return len(rows)

    # ---- reporting

    def report(self, row: Row) -> None:
        doc: dict[str, Any] = {
            "id": str(row["id"]),
            "outcome": row["state"],
            "attempts": row["attempts"],
            "error": row["last_error"],
            "permanent": row["permanent"],
        }
        body = json.dumps(doc).encode()
        status, _ = send(
            "post",
            row["event"]["callback_url"],
            signed_headers(self.config.secret, body),
            body,
            timeout=10,
            # The monolith is usually on a private network. The URL is safe to use,
            # because it came in an event signed by the monolith.
            allow_private_ips=True,
        )
        if status != 200:
            raise SendError(f"Received status code {status}")
        self.store.mark_reported(row["id"])

    def report_batch(self) -> int:
        rows = self.store.claim_reports(limit=20, delay=15)
        for row in rows:
            try:
                self.report(row)
            except SendError as e:
                logger.warning("Cannot report %s: %s", row["id"], e)
        return len(rows)

    # ---- main loops

    def _loop(self, step: Any) -> None:
        while not self.stop.is_set():
            try:
                busy = step() > 0
            except Exception:
                logger.exception("Database is not available, will try again")
                busy = False
                self.stop.wait(1)
            if not busy:
                self.stop.wait(self.config.poll_interval)

    def run(self) -> None:
        reporter = threading.Thread(target=self._loop, args=(self.report_batch,))
        reporter.start()
        self._loop(self.send_batch)
        # Let running attempts finish
        self.executor.shutdown(wait=True)
        reporter.join()


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    config = from_env()
    store = Store(config.dsn)
    store.migrate()
    worker = Worker(config, store)
    for signum in (signal.SIGTERM, signal.SIGINT):
        signal.signal(signum, lambda *args: worker.stop.set())
    logger.info("worker is running, concurrency %d", config.concurrency)
    worker.run()
    store.close()
    logger.info("worker stopped")


if __name__ == "__main__":
    main()

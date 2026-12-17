"""All SQL of the service. Time is always the database time, so clocks
of different workers do not have to agree."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from uuid import UUID

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from delivery.contract import DeliveryRequested

Row = dict[str, Any]
SCHEMA = Path(__file__).with_name("schema.sql")


class Store:
    def __init__(self, dsn: str, max_size: int = 15) -> None:
        self.pool = ConnectionPool(
            dsn,
            min_size=1,
            max_size=max_size,
            kwargs={"row_factory": dict_row},
            check=ConnectionPool.check_connection,
            open=True,
            timeout=5,
        )

    def close(self) -> None:
        self.pool.close()

    def _all(self, sql: str, params: tuple[Any, ...] = ()) -> list[Row]:
        with self.pool.connection() as conn:
            return conn.execute(sql, params).fetchall()  # type: ignore

    def _run(self, sql: str, params: tuple[Any, ...] = ()) -> int:
        with self.pool.connection() as conn:
            return conn.execute(sql, params).rowcount

    def migrate(self) -> None:
        with self.pool.connection() as conn:
            # The lock lets several processes start at the same time
            conn.execute("SELECT pg_advisory_xact_lock(8100)")
            conn.execute(SCHEMA.read_text())

    def ping(self) -> None:
        self._all("SELECT 1 AS ok")

    # ---- inbox

    def accept(self, event: DeliveryRequested) -> bool:
        """Store the event. Return False if we already have it."""

        sql = """INSERT INTO delivery (id, kind, ordering_key, sequence, event)
                 VALUES (%s, %s, %s, %s, %s)
                 ON CONFLICT (id) DO NOTHING"""
        doc = Jsonb(event.model_dump(mode="json"))
        params = (event.id, event.kind, event.ordering_key, event.sequence, doc)
        return self._run(sql, params) == 1

    # ---- sending

    def claim(self, limit: int, lease: int, max_attempts: int) -> list[Row]:
        """Take up to `limit` due deliveries, for `lease` seconds.

        A delivery whose lease has run out belongs to a worker that died.
        It is taken over like any other, unless it has no attempts left.

        `attempts` grows on every claim, and works as a fencing token: a worker
        that lost its lease cannot overwrite the result of its successor.

        """

        self._run(
            """UPDATE delivery SET state = 'dead', finished_at = now(),
                      last_error = 'Worker died during the last attempt'
               WHERE state = 'leased' AND lease_until < now() AND attempts >= %s""",
            (max_attempts,),
        )
        # New deliveries go before retries: an endpoint that keeps
        # failing should not delay the first attempts of others.
        # NOT EXISTS: wait for unfinished earlier deliveries with the same key.
        return self._all(
            """UPDATE delivery SET state = 'leased', attempts = attempts + 1,
                      lease_until = now() + make_interval(secs => %s)
               WHERE id IN (
                   SELECT id FROM delivery d
                   WHERE ((state = 'pending' AND next_attempt_at <= now())
                          OR (state = 'leased' AND lease_until < now()))
                     AND NOT EXISTS (
                         SELECT 1 FROM delivery earlier
                         WHERE earlier.ordering_key = d.ordering_key
                           AND earlier.sequence < d.sequence
                           AND earlier.state IN ('pending', 'leased'))
                   ORDER BY attempts, next_attempt_at
                   LIMIT %s
                   FOR UPDATE SKIP LOCKED
               )
               RETURNING id, kind, event, attempts""",
            (lease, limit),
        )

    def mark_delivered(self, id: UUID, attempt: int) -> bool:
        sql = """UPDATE delivery SET state = 'delivered', finished_at = now(),
                        last_error = ''
                 WHERE id = %s AND attempts = %s AND state = 'leased'"""
        return self._run(sql, (id, attempt)) == 1

    def mark_dead(self, id: UUID, attempt: int, error: str, permanent: bool) -> bool:
        sql = """UPDATE delivery SET state = 'dead', finished_at = now(),
                        last_error = %s, permanent = %s
                 WHERE id = %s AND attempts = %s AND state = 'leased'"""
        return self._run(sql, (error, permanent, id, attempt)) == 1

    def schedule_retry(self, id: UUID, attempt: int, error: str, delay: float) -> bool:
        sql = """UPDATE delivery SET state = 'pending', last_error = %s,
                        next_attempt_at = now() + make_interval(secs => %s)
                 WHERE id = %s AND attempts = %s AND state = 'leased'"""
        return self._run(sql, (error, delay, id, attempt)) == 1

    # ---- reporting the outcome to the monolith

    def claim_reports(self, limit: int, delay: int) -> list[Row]:
        """Take unreported outcomes. If we die, they are due again after `delay`."""

        return self._all(
            """UPDATE delivery SET report_attempts = report_attempts + 1,
                      next_report_at = now()
                          + make_interval(secs => %s * least(report_attempts + 1, 20))
               WHERE id IN (
                   SELECT id FROM delivery
                   WHERE state IN ('delivered', 'dead') AND reported_at IS NULL
                     AND next_report_at <= now()
                   ORDER BY next_report_at LIMIT %s
                   FOR UPDATE SKIP LOCKED
               )
               RETURNING id, event, state, attempts, last_error, permanent""",
            (delay, limit),
        )

    def mark_reported(self, id: UUID) -> None:
        # The event contains credentials. A delivered one is not needed any more,
        # a dead one is kept so that an operator can replay it.
        sql = """UPDATE delivery SET reported_at = now(),
                        event = CASE WHEN state = 'dead' THEN event END
                 WHERE id = %s AND state IN ('delivered', 'dead')"""
        self._run(sql, (id,))

    # ---- operations

    def stats(self) -> dict[str, int]:
        rows = self._all("SELECT state, count(*) AS n FROM delivery GROUP BY state")
        result = dict.fromkeys(("pending", "leased", "delivered", "dead"), 0)
        result.update({row["state"]: row["n"] for row in rows})
        return result

    def dead_letters(self) -> list[Row]:
        return self._all(
            """SELECT id, kind, attempts, last_error, finished_at FROM delivery
               WHERE state = 'dead' ORDER BY finished_at"""
        )

    def replay(self, id: UUID) -> bool:
        sql = """UPDATE delivery SET state = 'pending', attempts = 0, permanent = false,
                        next_attempt_at = now(), finished_at = NULL, reported_at = NULL,
                        report_attempts = 0, next_report_at = now()
                 WHERE id = %s AND state = 'dead'"""
        return self._run(sql, (id,)) == 1

    def prune(self, days: int) -> int:
        sql = """DELETE FROM delivery WHERE reported_at IS NOT NULL
                 AND finished_at < now() - make_interval(days => %s)"""
        return self._run(sql, (days,))

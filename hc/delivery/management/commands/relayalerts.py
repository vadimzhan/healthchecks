from __future__ import annotations

import signal
import time
from argparse import ArgumentParser
from datetime import timedelta as td
from types import FrameType
from typing import Any

from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils.timezone import now

from hc.delivery.models import OutboxEvent
from hc.delivery.outbox import RelayError, publish

# An event that has no reported outcome for this long is published again.
# Must be longer than the time the service needs to use up all attempts.
STALE_AFTER = td(hours=1)


class Command(BaseCommand):
    help = "Publishes outbox events to the delivery service"
    shutdown = False

    def add_arguments(self, parser: ArgumentParser) -> None:
        parser.add_argument("--once", action="store_true", help="Run once and exit")

    def relay_one(self) -> bool:
        """Publish the oldest unpublished event. Return False if there is none."""

        with transaction.atomic():
            # Several relays can run at once: each one skips rows locked by others.
            q = OutboxEvent.objects.select_for_update(skip_locked=True)
            q = q.filter(published=None, completed=None).order_by("id")
            event = q.first()
            if event is None:
                return False
            publish(event)
            return True

    def requeue_stale(self) -> int:
        q = OutboxEvent.objects.filter(completed=None)
        return q.filter(published__lt=now() - STALE_AFTER).update(published=None)

    def on_signal(self, signum: int, frame: FrameType | None) -> None:
        self.shutdown = True

    def handle(self, once: bool, **options: Any) -> str:
        signal.signal(signal.SIGTERM, self.on_signal)
        signal.signal(signal.SIGINT, self.on_signal)

        delay, next_requeue = 0.5, 0.0
        while not self.shutdown:
            if time.monotonic() >= next_requeue:
                if num_stale := self.requeue_stale():
                    self.stdout.write(f"Publishing {num_stale} stale events again")
                next_requeue = time.monotonic() + 60

            try:
                while not self.shutdown and self.relay_one():
                    delay = 0.5
            except RelayError as e:
                # Events are safe in the outbox. Wait and try again, slower every time
                delay = min(delay * 2, 30)
                self.stdout.write(f"{e}. Will retry in {delay:.0f}s")

            if once:
                break
            time.sleep(delay)

        return "relayalerts stopped"

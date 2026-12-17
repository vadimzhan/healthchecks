from __future__ import annotations

from argparse import ArgumentParser
from typing import Any

from django.core.management.base import BaseCommand
from django.db import transaction

from hc.api.transports import HttpTransport, OutgoingRequest, TransportError
from hc.delivery.models import OutboxEvent
from hc.delivery.outbox import complete


class Command(BaseCommand):
    help = """Rollback tool: sends waiting outbox events from the monolith.

    Use it when the delivery service is switched off. Stop relayalerts first.

    """

    def add_arguments(self, parser: ArgumentParser) -> None:
        parser.add_argument(
            "--include-unconfirmed",
            action="store_true",
            help="Also send events that the service has accepted but has not "
            "reported on. Can produce duplicates. Use if the service is lost.",
        )

    def drain_one(self, include_unconfirmed: bool) -> bool:
        with transaction.atomic():
            q = OutboxEvent.objects.select_for_update(skip_locked=True)
            q = q.filter(completed=None)
            if not include_unconfirmed:
                q = q.filter(published=None)
            event = q.order_by("id").first()
            if event is None:
                return False

            channel = event.notification.channel
            spec = event.payload["request"]
            body = spec["body"]
            headers = dict(spec["headers"])
            headers["Idempotency-Key"] = event.payload["id"]
            req = OutgoingRequest(
                spec["method"],
                spec["url"],
                headers=headers,
                data=None if body is None else body.encode(),
            )
            transport = channel.transport
            assert isinstance(transport, HttpTransport)
            error, permanent = "", False
            try:
                transport.send_request(req)
            except TransportError as e:
                error, permanent = e.message, e.permanent
            complete(event, error, permanent)
            return True

    def handle(self, include_unconfirmed: bool, **options: Any) -> str:
        num_sent = 0
        while self.drain_one(include_unconfirmed):
            num_sent += 1
        return f"Drained {num_sent} events"

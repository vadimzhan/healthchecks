from __future__ import annotations

import json
from typing import Any

from django.core.management.base import BaseCommand
from django.utils.timezone import now

from hc.delivery.models import OutboxEvent


class Command(BaseCommand):
    help = "Prints the state of the outbox as JSON, for monitoring and rollback"

    def handle(self, **options: Any) -> str:
        q = OutboxEvent.objects.filter(completed=None)
        waiting = q.filter(published=None).order_by("id")
        oldest = waiting.first()
        age = (now() - oldest.created).total_seconds() if oldest else 0
        return json.dumps(
            {
                "waiting": waiting.count(),
                "unconfirmed": q.exclude(published=None).count(),
                "oldest_waiting_seconds": round(age, 1),
            }
        )

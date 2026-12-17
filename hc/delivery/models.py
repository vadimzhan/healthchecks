from __future__ import annotations

from typing import Any

from django.db import models
from django.utils.timezone import now

from hc.api.models import Notification


class OutboxEvent(models.Model):
    """A notification that the delivery service must send.

    The row is written in the same transaction that marks the flip as processed,
    so either both changes are saved, or none of them.

    Life cycle:

    * published=None, completed=None: waiting for the relay
    * published set,  completed=None: accepted by the service, outcome unknown
    * completed set:                  the service has reported the outcome

    The event id is `notification.code`. It is also the idempotency key.

    """

    id = models.BigAutoField(primary_key=True)
    notification = models.OneToOneField(Notification, models.CASCADE)
    # Contains credentials (webhook URLs, headers), so it is erased on completion
    payload: models.JSONField[Any, Any] = models.JSONField(default=dict)
    created = models.DateTimeField(default=now)
    published = models.DateTimeField(null=True, blank=True)
    completed = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = (
            models.Index(
                fields=["id"],
                name="delivery_outbox_unpublished",
                condition=models.Q(published=None, completed=None),
            ),
        )

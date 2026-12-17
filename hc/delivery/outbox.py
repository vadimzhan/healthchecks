from __future__ import annotations

import json
import logging
import urllib.error
import urllib.request

from django.conf import settings
from django.db import transaction
from django.utils.timezone import now

from hc.api.models import Channel, Flip, Notification
from hc.api.transports import HttpTransport, TransportError
from hc.delivery.contract import make_event, signed_headers
from hc.delivery.models import OutboxEvent
from hc.lib.urls import absolute_reverse

logger = logging.getLogger("hc")


def is_extracted(channel: Channel) -> bool:
    """Return True if this channel is served by the delivery service.

    This is the switch of the migration: an empty ALERT_DELIVERY_KINDS
    means that everything goes the old way.

    """

    return channel.kind in settings.ALERT_DELIVERY_KINDS


def enqueue(flip: Flip) -> int:
    """Write one outbox event per extracted channel, return the number of events.

    Must be called inside the transaction that marks the flip as processed.

    """

    num_events = 0
    if not settings.ALERT_DELIVERY_KINDS:
        return num_events

    for channel in flip.select_channels():
        if is_extracted(channel):
            num_events += _enqueue_one(flip, channel)
    return num_events


def _enqueue_one(flip: Flip, channel: Channel) -> int:
    n = Notification(channel=channel, owner=flip.owner)
    n.check_status = flip.new_status
    n.error = "Sending"

    transport = channel.transport
    assert isinstance(transport, HttpTransport)
    try:
        # The savepoint protects other channels: if one message cannot be rendered,
        # the rest of them must still go out.
        with transaction.atomic():
            request = transport.build_request(flip)
            n.save()
            payload = make_event(
                event_id=str(n.code),
                kind=channel.kind,
                status=flip.new_status,
                ordering_key=f"{flip.owner.code}:{channel.code}",
                sequence=flip.id,
                callback_url=absolute_reverse("hc-delivery-result", args=[n.code]),
                request=request,
                permanent_failures=transport.permanent_failures,
            )
            OutboxEvent.objects.create(notification=n, payload=payload)
            return 1
    except TransportError as e:
        error = e.message
    except Exception as e:
        logger.error("Cannot render notification", exc_info=e)
        error = "Internal error while preparing the notification"

    n.pk = None
    n.error = error
    n.save()
    Channel.objects.filter(id=channel.id).update(last_notify=now(), last_error=error)
    return 0


class RelayError(Exception):
    pass


def publish(event: OutboxEvent) -> None:
    """Hand one event over to the delivery service.

    The service answers 202 only after the event is stored in its database.
    If we crash after that but before saving `published`, we will publish the event
    again, and the service will recognize the duplicate by its id.

    """

    body = json.dumps(event.payload).encode()
    req = urllib.request.Request(
        settings.ALERT_DELIVERY_URL + "/v1/deliveries",
        data=body,
        headers=signed_headers(settings.ALERT_DELIVERY_SECRET, body),
        method="POST",
    )
    try:
        # The URL comes from settings, and its scheme is checked in apps.py
        with urllib.request.urlopen(req, timeout=5) as response:  # nosec B310
            if response.status not in (200, 202):
                raise RelayError(f"Unexpected status code {response.status}")
    except urllib.error.HTTPError as e:
        raise RelayError(f"Received status code {e.code}")
    except OSError as e:
        raise RelayError(f"Delivery service is not reachable: {e}")

    # The service can report the outcome before we get here,
    # so update only this column.
    OutboxEvent.objects.filter(id=event.id).update(published=now())


def complete(event: OutboxEvent, error: str, permanent: bool = False) -> None:
    """Save the outcome. Safe to call more than once."""

    n = event.notification
    with transaction.atomic():
        # The outcome can change later, if an operator replays a dead letter
        Notification.objects.filter(id=n.id).update(error=error[:200])

        q = OutboxEvent.objects.filter(id=event.id, completed=None)
        if not q.update(completed=now(), payload={}):
            return  # A repeated report, the channel is already up to date

        channel_q = Channel.objects.filter(id=n.channel_id)
        channel_q.update(
            last_notify=now(),
            last_notify_duration=now() - n.created,
            last_error=error[:200],
        )
        if permanent:
            channel_q.update(disabled=True)

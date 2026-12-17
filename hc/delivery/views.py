from __future__ import annotations

import json
from uuid import UUID

from django.conf import settings
from django.http import HttpRequest, HttpResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from hc.delivery.contract import verify
from hc.delivery.models import OutboxEvent
from hc.delivery.outbox import complete


@csrf_exempt
@require_POST
def result(request: HttpRequest, code: UUID) -> HttpResponse:
    """Receive the final outcome of a delivery from the delivery service."""

    timestamp = request.headers.get("X-Delivery-Timestamp", "")
    signature = request.headers.get("X-Delivery-Signature", "")
    secret = settings.ALERT_DELIVERY_SECRET
    if not verify(secret, timestamp, signature, request.body):
        return HttpResponse(status=401)

    try:
        doc = json.loads(request.body)
        outcome, error = doc["outcome"], str(doc["error"])
        permanent = doc["permanent"] is True
        id_matches = doc["id"] == str(code)
    except (ValueError, KeyError, TypeError):
        return HttpResponse(status=400)

    if not id_matches or outcome not in ("delivered", "dead"):
        return HttpResponse(status=400)

    event = OutboxEvent.objects.filter(notification__code=code).first()
    if event:
        complete(event, "" if outcome == "delivered" else error, permanent)

    # If the check or the channel has been deleted in the meantime, there is nothing
    # to update. Return 200 so that the service does not retry.
    return HttpResponse()

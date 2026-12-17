from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from django.apps import AppConfig
from django.conf import settings
from django.core.checks import Error, register

# Integrations whose transport classes implement build_request()
SUPPORTED_KINDS = frozenset(("slack", "webhook"))


class DeliveryConfig(AppConfig):
    name = "hc.delivery"


@register()  # E001, E002, E003
def settings_check(
    app_configs: Sequence[AppConfig] | None,
    databases: Sequence[str] | None,
    **kwargs: dict[str, Any],
) -> list[Error]:
    items = []
    if unknown := settings.ALERT_DELIVERY_KINDS - SUPPORTED_KINDS:
        items.append(
            Error(
                f"ALERT_DELIVERY_KINDS has unsupported values: {sorted(unknown)}",
                hint=f"Supported values: {sorted(SUPPORTED_KINDS)}",
                id="hc.delivery.E001",
            )
        )
    if settings.ALERT_DELIVERY_KINDS and not settings.ALERT_DELIVERY_SECRET:
        items.append(
            Error(
                "ALERT_DELIVERY_SECRET is not set",
                hint="Use the same random value here and in the delivery service",
                id="hc.delivery.E002",
            )
        )
    if not settings.ALERT_DELIVERY_URL.startswith(("http://", "https://")):
        items.append(
            Error(
                "ALERT_DELIVERY_URL must start with http:// or https://",
                id="hc.delivery.E003",
            )
        )
    return items

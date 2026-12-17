from __future__ import annotations

from django.urls import path

from hc.delivery import views

urlpatterns = [
    path(
        "api/internal/deliveries/<uuid:code>/result",
        views.result,
        name="hc-delivery-result",
    ),
]

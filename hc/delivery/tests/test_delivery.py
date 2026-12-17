from __future__ import annotations

import json
import uuid
from datetime import timedelta as td
from io import StringIO
from pathlib import Path
from typing import Any
from unittest.mock import Mock, patch

from django.conf import settings
from django.core.management import call_command
from django.test.utils import override_settings
from django.utils.timezone import now

from hc.api.management.commands.sendalerts import Command, notify
from hc.api.models import Channel, Check, Flip, Notification
from hc.delivery import outbox
from hc.delivery.apps import SUPPORTED_KINDS, settings_check
from hc.delivery.contract import sign, signed_headers, verify
from hc.delivery.management.commands.relayalerts import Command as Relay
from hc.delivery.models import OutboxEvent
from hc.delivery.outbox import RelayError
from hc.test import BaseTestCase, TestHttpResponse

CONTRACTS = Path(settings.BASE_DIR) / "contracts"
SECRET = "test-secret"
CURL = "hc.api.transports.curl.request"


@override_settings(
    ALERT_DELIVERY_KINDS=frozenset(["webhook", "slack"]), ALERT_DELIVERY_SECRET=SECRET
)
class DeliveryTestCase(BaseTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.check = Check(project=self.project, name="Foo", status="down")
        self.check.last_ping = now()
        self.check.save()
        self.webhook = self.create_channel("webhook", self.webhook_value())
        self.flip = self.create_flip()

    def webhook_value(self, **kwargs: Any) -> str:
        spec = {
            "method_down": "POST",
            "url_down": "http://example.org/$NAME",
            "body_down": "$NAME is $STATUS",
            "headers_down": {"X-Token": "s3cret"},
            "method_up": "GET",
            "url_up": "",
            "body_up": "",
            "headers_up": {},
        }
        return json.dumps({**spec, **kwargs})

    def create_channel(self, kind: str, value: str) -> Channel:
        channel = Channel(project=self.project, kind=kind, value=value)
        channel.save()
        channel.checks.add(self.check)
        return channel

    def create_flip(self) -> Flip:
        flip = Flip(owner=self.check, created=now())
        flip.old_status, flip.new_status, flip.reason = "up", "down", "timeout"
        flip.save()
        return flip

    def process_flip(self) -> None:
        """Run the main thread part of sendalerts, but not the legacy sending."""

        command = Command(stdout=Mock())
        command.executor = Mock()
        self.assertTrue(command.process_one_flip())

    def report(self, event: OutboxEvent, **kwargs: Any) -> TestHttpResponse:
        doc: dict[str, Any] = {"id": str(event.notification.code)}
        doc |= {"outcome": "delivered", "error": "", "permanent": False, "attempts": 1}
        doc |= kwargs
        body = json.dumps(doc).encode()
        headers = signed_headers(SECRET, body)
        headers.pop("Content-Type")
        url = f"/api/internal/deliveries/{event.notification.code}/result"
        return self.client.post(
            url, body, content_type="application/json", headers=headers
        )


class OutboxTestCase(DeliveryTestCase):
    def test_it_writes_event(self) -> None:
        self.process_flip()

        self.flip.refresh_from_db()
        self.assertTrue(self.flip.processed)

        event = OutboxEvent.objects.get()
        self.assertIsNone(event.published)
        self.assertEqual(event.notification.error, "Sending")
        self.assertEqual(event.payload["id"], str(event.notification.code))
        self.assertEqual(event.payload["sequence"], self.flip.id)
        request = event.payload["request"]
        self.assertEqual(request["method"], "post")
        self.assertEqual(request["url"], "http://example.org/Foo")
        self.assertEqual(request["headers"], {"X-Token": "s3cret"})
        self.assertEqual(request["body"], "Foo is down")

    def test_flip_and_event_are_saved_together(self) -> None:
        """If the process dies while writing events, the flip must stay unprocessed."""

        with patch("hc.delivery.outbox.enqueue", side_effect=SystemExit):
            with self.assertRaises(SystemExit):
                self.process_flip()

        self.flip.refresh_from_db()
        self.assertIsNone(self.flip.processed)
        self.assertFalse(OutboxEvent.objects.exists())

    @patch(CURL, autospec=True)
    def test_legacy_path_skips_extracted_channels(self, mock_request: Mock) -> None:
        mock_request.return_value.status_code = 200
        self.create_channel("mattermost", "http://example.org/mm")

        notify(self.flip)
        # Only mattermost, not webhook:
        self.assertEqual(mock_request.call_count, 1)
        self.assertEqual(mock_request.call_args.args[1], "http://example.org/mm")

    @override_settings(ALERT_DELIVERY_KINDS=frozenset())
    @patch(CURL, autospec=True)
    def test_switch_off_restores_legacy_path(self, mock_request: Mock) -> None:
        mock_request.return_value.status_code = 200
        self.process_flip()
        self.assertFalse(OutboxEvent.objects.exists())

        notify(self.flip)
        self.assertEqual(mock_request.call_count, 1)

    def test_bad_message_does_not_block_other_channels(self) -> None:
        self.create_channel("slack", "http://example.org/slack")
        target = "hc.integrations.webhook.transport.Webhook.build_request"
        with (
            patch(target, side_effect=RuntimeError),
            patch("hc.delivery.outbox.logger"),
        ):
            self.process_flip()

        event = OutboxEvent.objects.get()
        self.assertEqual(event.payload["kind"], "slack")
        n = Notification.objects.get(channel=self.webhook)
        self.assertIn("Internal error", n.error)

    @override_settings(WEBHOOKS_ENABLED=False)
    def test_it_records_transport_error(self) -> None:
        self.process_flip()
        self.assertFalse(OutboxEvent.objects.exists())
        n = Notification.objects.get()
        self.assertEqual(n.error, "Webhook notifications are not enabled.")

    def test_old_and_new_path_send_the_same_request(self) -> None:
        """The characterization test of the migration."""

        self.create_channel("slack", "http://example.org/slack")
        with patch(CURL, autospec=True) as mock_request:
            mock_request.return_value.status_code = 200
            for channel in self.check.channel_set.all():
                channel.notify(self.flip)

        legacy = {}
        for call in mock_request.call_args_list:
            body = call.kwargs["data"]
            if call.kwargs["json"] is not None:
                body = json.dumps(call.kwargs["json"]).encode()
            legacy[call.args[1]] = (call.args[0], body)

        outbox.enqueue(self.flip)
        new = {}
        for event in OutboxEvent.objects.all():
            r = event.payload["request"]
            new[r["url"]] = (r["method"], r["body"].encode())

        self.assertEqual(len(legacy), 2)
        self.assertEqual(new, legacy)


class RelayTestCase(DeliveryTestCase):
    def setUp(self) -> None:
        super().setUp()
        outbox.enqueue(self.flip)
        self.event = OutboxEvent.objects.get()

    @patch("hc.delivery.outbox.urllib.request.urlopen")
    def test_it_publishes_signed_event(self, urlopen: Mock) -> None:
        urlopen.return_value.__enter__.return_value.status = 202
        self.assertTrue(Relay().relay_one())
        self.assertFalse(Relay().relay_one())

        req = urlopen.call_args.args[0]
        headers = {k.lower(): v for k, v in req.headers.items()}
        self.assertEqual(json.loads(req.data), self.event.payload)
        ts, signature = headers["x-delivery-timestamp"], headers["x-delivery-signature"]
        self.assertTrue(verify(SECRET, ts, signature, req.data))
        self.event.refresh_from_db()
        self.assertTrue(self.event.published)

    @patch("hc.delivery.outbox.urllib.request.urlopen", side_effect=OSError("refused"))
    def test_it_keeps_event_when_service_is_down(self, urlopen: Mock) -> None:
        with self.assertRaises(RelayError):
            Relay().relay_one()
        self.event.refresh_from_db()
        self.assertIsNone(self.event.published)

        stdout = StringIO()
        call_command("outboxstatus", stdout=stdout)
        self.assertEqual(json.loads(stdout.getvalue())["waiting"], 1)

    @patch("hc.delivery.outbox.urllib.request.urlopen")
    def test_relay_command_works(self, urlopen: Mock) -> None:
        stdout = StringIO()
        urlopen.side_effect = OSError("refused")
        call_command("relayalerts", "--once", stdout=stdout)
        self.assertIn("not reachable", stdout.getvalue())

        urlopen.side_effect = None
        urlopen.return_value.__enter__.return_value.status = 202
        call_command("relayalerts", "--once", stdout=stdout)
        self.event.refresh_from_db()
        self.assertTrue(self.event.published)

    def test_it_publishes_stale_events_again(self) -> None:
        self.event.published = now() - td(hours=2)
        self.event.save()
        self.assertEqual(Relay().requeue_stale(), 1)
        self.event.refresh_from_db()
        self.assertIsNone(self.event.published)

    @patch(CURL, autospec=True)
    def test_drain_sends_waiting_events(self, mock_request: Mock) -> None:
        mock_request.return_value.status_code = 200
        call_command("drainoutbox", stdout=StringIO())

        self.assertEqual(mock_request.call_count, 1)
        self.assertEqual(mock_request.call_args.kwargs["data"], b"Foo is down")
        headers = mock_request.call_args.kwargs["headers"]
        self.assertEqual(headers["Idempotency-Key"], self.event.payload["id"])
        self.event.refresh_from_db()
        self.assertTrue(self.event.completed)
        self.assertEqual(self.event.notification.error, "")

    @patch(CURL, autospec=True)
    def test_drain_can_include_unconfirmed(self, mock_request: Mock) -> None:
        mock_request.return_value.status_code = 200
        OutboxEvent.objects.update(published=now())
        call_command("drainoutbox", stdout=StringIO())
        self.assertEqual(mock_request.call_count, 0)
        call_command("drainoutbox", "--include-unconfirmed", stdout=StringIO())
        self.assertEqual(mock_request.call_count, 1)


class ResultTestCase(DeliveryTestCase):
    def setUp(self) -> None:
        super().setUp()
        outbox.enqueue(self.flip)
        self.event = OutboxEvent.objects.get()

    def test_it_handles_delivered(self) -> None:
        self.assertEqual(self.report(self.event).status_code, 200)

        self.event.refresh_from_db()
        self.assertTrue(self.event.completed)
        # Credentials must be gone
        self.assertEqual(self.event.payload, {})
        self.assertEqual(self.event.notification.error, "")
        self.webhook.refresh_from_db()
        self.assertTrue(self.webhook.last_notify)
        self.assertEqual(self.webhook.last_error, "")

    def test_it_handles_permanent_failure(self) -> None:
        self.report(self.event, outcome="dead", error="Gone", permanent=True)
        self.webhook.refresh_from_db()
        self.assertEqual(self.webhook.last_error, "Gone")
        self.assertTrue(self.webhook.disabled)

    def test_replayed_delivery_clears_the_error(self) -> None:
        self.report(self.event, outcome="dead", error="Timeout")
        self.report(self.event)
        self.assertEqual(Notification.objects.get().error, "")

    def test_it_rejects_bad_signature(self) -> None:
        with override_settings(ALERT_DELIVERY_SECRET="another"):
            self.assertEqual(self.report(self.event).status_code, 401)
        self.event.refresh_from_db()
        self.assertIsNone(self.event.completed)

    def test_it_rejects_bad_input(self) -> None:
        r = self.report(self.event, outcome="surprise")
        self.assertEqual(r.status_code, 400)
        r = self.report(self.event, id=str(uuid.uuid4()))
        self.assertEqual(r.status_code, 400)

    def test_it_ignores_deleted_notification(self) -> None:
        self.assertTrue(self.event.notification)  # load before deleting
        Notification.objects.all().delete()
        self.assertEqual(self.report(self.event).status_code, 200)


class ContractTestCase(DeliveryTestCase):
    def test_signature_matches_the_example(self) -> None:
        doc = json.loads((CONTRACTS / "signature.example.json").read_text())
        result = sign(doc["secret"], doc["timestamp"], doc["body"].encode())
        self.assertEqual(result, doc["signature"])

    def test_event_has_the_same_shape_as_the_example(self) -> None:
        path = CONTRACTS / "delivery-request.v1.example.json"
        example = json.loads(path.read_text())
        outbox.enqueue(self.flip)
        payload = OutboxEvent.objects.get().payload
        self.assertEqual(payload.keys(), example.keys())
        self.assertEqual(payload["request"].keys(), example["request"].keys())
        for key, value in example.items():
            self.assertIs(type(payload[key]), type(value), key)

    def test_verify_rejects_old_timestamp(self) -> None:
        self.assertFalse(verify("s", "1700000000", sign("s", 1700000000, b""), b""))
        self.assertFalse(verify("s", "junk", "", b""))


class SettingsCheckTestCase(DeliveryTestCase):
    def test_it_accepts_good_settings(self) -> None:
        self.assertEqual(settings_check(None, None), [])

    @override_settings(ALERT_DELIVERY_KINDS=frozenset(["webhook", "email"]))
    def test_it_rejects_unsupported_kind(self) -> None:
        self.assertEqual(settings_check(None, None)[0].id, "hc.delivery.E001")

    @override_settings(ALERT_DELIVERY_SECRET="")
    def test_it_requires_secret(self) -> None:
        self.assertEqual(settings_check(None, None)[0].id, "hc.delivery.E002")

    @override_settings(ALERT_DELIVERY_URL="file:///etc/passwd")
    def test_it_rejects_bad_url(self) -> None:
        self.assertEqual(settings_check(None, None)[0].id, "hc.delivery.E003")

    def test_supported_kinds_can_render(self) -> None:
        from hc.api.transports import HttpTransport

        for kind in SUPPORTED_KINDS:
            transport = Channel(kind=kind).transport
            base = HttpTransport.build_request
            self.assertIsNot(type(transport).build_request, base, kind)  # type: ignore

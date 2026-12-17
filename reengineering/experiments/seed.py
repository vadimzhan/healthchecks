"""Create checks that go down one after another. Run by run.py inside the repo under test."""

import json
import os
import sys
from datetime import datetime, timedelta, timezone

import django

sys.path.insert(0, os.getcwd())
os.environ["DJANGO_SETTINGS_MODULE"] = "hc.settings"
django.setup()

from django.contrib.auth.models import User  # noqa: E402

from hc.accounts.models import Project  # noqa: E402
from hc.api.models import Channel, Check  # noqa: E402

plan = json.load(sys.stdin)  # [{"at": seconds, "kind": ..., "path": ...}, ...]
start = datetime.fromtimestamp(float(sys.argv[1]), timezone.utc)
receiver = sys.argv[2]
hour = timedelta(hours=1)

user = User.objects.create(username="u", email="u@example.org")
project = Project.objects.create(owner=user, name="Experiment")
checks: dict[int, Check] = {}
for i, item in enumerate(plan):
    down_at = start + timedelta(seconds=item["at"])
    # Items with the same "check" are several channels of one check
    key = item.get("check", i)
    if key not in checks:
        checks[key] = Check.objects.create(
            project=project,
            name=f"check-{key}",
            status="up",
            timeout=hour,
            grace=hour,
            last_ping=down_at - 2 * hour,
            alert_after=down_at,
        )
    url = f"{receiver}{item['path']}/{i}"
    if item["kind"] == "webhook":
        spec = {"method_down": "POST", "url_down": url, "body_down": "$NAME $STATUS"}
        spec |= {"headers_down": {}, "method_up": "GET", "url_up": ""}
        spec |= {"body_up": "", "headers_up": {}}
        value = json.dumps(spec)
    else:
        value = url
    channel = Channel.objects.create(project=project, kind=item["kind"], value=value)
    channel.checks.add(checks[key])

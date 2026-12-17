#!/bin/bash
# Starts the service from the image in DELIVERY_IMAGE, sends one signed event.
set -euo pipefail
cd "$(dirname "$0")"
trap 'docker compose down -v' EXIT
docker compose up -d --no-build

for _ in $(seq 60); do
    curl -fs localhost:8100/readyz && break
    sleep 1
done
curl -fs localhost:8100/readyz

BODY=$(tr -d '\n' < ../../contracts/delivery-request.v1.example.json)
TS=$(date +%s)
SIG=$(printf '%s.%s' "$TS" "$BODY" | openssl dgst -sha256 -hmac "$ALERT_DELIVERY_SECRET" | sed 's/.* //')
post() {
    curl -s -o /dev/null -w '%{http_code}' localhost:8100/v1/deliveries \
        -H "X-Delivery-Timestamp: $TS" -H "X-Delivery-Signature: $1" --data-raw "$BODY"
}
[ "$(post bad)" = 401 ]
[ "$(post "$SIG")" = 202 ]
[ "$(post "$SIG")" = 200 ] # a duplicate
curl -fs localhost:8100/metrics
echo "Smoke test passed"

# Rollback procedure

## When to roll back

Any one of these, for 5 minutes, during the rollout:

* the oldest waiting event is older than 60 seconds (`manage.py outboxstatus`)
* the share of dead deliveries is higher than the share of failed notifications before the migration
* the service does not answer on `/readyz`

## How

| Step | Command | Expected result |
|---|---|---|
| 1. Stop the relay | `docker compose stop relay` | No new events reach the service |
| 2. Switch the old path on | set `ALERT_DELIVERY_KINDS=` and restart `web` | New alerts are sent by the monolith |
| 3. Look at the outbox | `manage.py outboxstatus` | Shows `waiting` and `unconfirmed` |
| 4. Send what is waiting | `manage.py drainoutbox` | `waiting` is 0 |
| 5a. The service works | leave it running | `unconfirmed` goes to 0 by itself |
| 5b. The service is lost | `manage.py drainoutbox --include-unconfirmed` | `unconfirmed` is 0, duplicates are possible |

Steps 1 and 2 can be repeated safely. The database migration adds one table and changes nothing else, so it does not have to
be reverted. To remove it: `manage.py migrate delivery zero`, after the outbox is empty.

CI runs this procedure on every push, with the service killed (variant 5b).

## Going forward again

Set `ALERT_DELIVERY_KINDS`, restart `web`, start `relay`. Nothing has to be copied back.

## Recovery of the service database

The monolith keeps the payload of an event until the outcome is reported. If the service database is lost, start the service with an
empty one: the relay publishes unconfirmed events again after one hour. To do it at once, use step 5b.

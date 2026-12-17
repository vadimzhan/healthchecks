# ADR-001: Extract alert delivery into a service, with a transactional outbox

Status: accepted for `webhook` and `slack`. Date: 2026-12-17.

## Context

* An alert is the product of this system. A lost alert means that a user does not know about a failed job.
* `sendalerts` gives at-most-once delivery: it claims a flip, then sends. A crash in between loses the alert.
* Retries happen at once, three times in a row. A receiver that is down for a minute never gets the alert.
* One thread sends all notifications of a flip. A hanging receiver holds it for up to 90 seconds.
* The maintainers prefer few moving parts. Commit `e581a8fa` removed a connection pool for this reason.

## Decision

1. Save the event in the same transaction that marks the flip as processed (transactional outbox).
2. Send from a separate service with its own database. No shared tables, no shared code.
3. Connect the two with signed HTTP requests and a versioned contract. No message broker.
4. Accept at-least-once delivery. Every message has a stable `Idempotency-Key`.
5. Move one integration at a time, behind a setting. Keep the old path until all of them are moved.

## Why not something simpler

Marking the flip *after* sending is a smaller change, but then a crash repeats the whole flip, including channels
that have already been notified. It also does nothing about hanging receivers and long outages.

A worker inside the monolith, with the same outbox, gives the same reliability at a lower price. It is the better choice
for a small self-hosted installation. The separate service wins when isolation matters: user-supplied
URLs are called from a process that has no access to accounts, projects and pings, and it can be deployed and scaled alone.

## Why not a message broker

The outbox and the inbox already store events durably. At this volume a broker would add a system to run, back up and
secure, and would not remove either table: the outbox is still needed to publish without losing events, and the inbox
to recognize duplicates. The contract does not depend on HTTP, so a broker can be added later between the relay and the service.

## Consequences

* Good: a crash of any process does not lose an alert of a moved integration.
* Bad: receivers can get duplicates after a crash. Those who care must check the `Idempotency-Key`.
* Bad: one more service, one more database, and extra latency from polling.
* Bad: two delivery paths exist until the migration is finished.

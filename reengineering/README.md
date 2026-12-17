# Reengineering: from in-process alerts to a delivery service

Final project for SFT7303 Software Development Management and Reengineering.
Topic 3: migration from a monolith to microservices.

The system is [Healthchecks](https://github.com/healthchecks/healthchecks) v5.1, an open-source monitoring
service. It tells users that their scheduled jobs have stopped. The branch starts at the release
commit `484ecda4`, so `git diff 484ecda4..HEAD` shows the whole change.

## The problem

`sendalerts` marks a status change as processed *before* it sends the notifications. If the process dies in
between, nobody retries: the alert is lost, and its record says "Sending" forever.

## The change

```
            monolith                                       delivery service
 sendalerts ──► outbox table ──► relayalerts ──HTTP──► inbox table ──► worker ──► receiver
 (one transaction)    ▲                                                   │
                      └───────────────── outcome ◄────────────────────────┘
```

| Where | What |
|---|---|
| `hc/delivery/` | The outbox, the relay, the endpoint for outcomes, the rollback command |
| `services/delivery/` | The service: HTTP API, worker, its own database schema, tests |
| `contracts/` | The event format and signature examples. Both test suites check them |
| `reengineering/experiments/` | Fault injection: the same faults for the old and the new design |
| `reengineering/governance/` | Backlog, risks, alternatives, and the script that computes the plan |
| `reengineering/evidence/` | Measurements used in the report |
| `.github/workflows/delivery.yml` | The pipeline |

Documents: [decision record](ADR-001-delivery-service.md), [rollback procedure](ROLLBACK.md).

## Run it

The short way: `reengineering/demo.sh` crashes the old and the new version side by side and prints what was lost (about 3 minutes).
It needs Python 3.12, and Docker or a running PostgreSQL 16.

Step by step:

```bash
python3.12 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt -r requirements-dev.txt -r services/delivery/requirements-dev.txt
export SECRET_KEY=dummy PGHOST=localhost PGPORT=5432 PGUSER=postgres

# Tests of the monolith, then of the service
python manage.py test
createdb delivery_test
(cd services/delivery && TEST_DSN="dbname=delivery_test" python -m pytest)

# The experiments, one run at a time, about 2 minutes each
git worktree add ../baseline 484ecda4
cd reengineering/experiments
python run.py --mode legacy  --repo ../../../baseline --scenario crash --delay 1 --wait 25
python run.py --mode service --repo ../..             --scenario crash --delay 1
```

With Docker: `docker/docker-compose.delivery.yml` adds the service to the standard installation.

## Settings

| Monolith | Meaning |
|---|---|
| `ALERT_DELIVERY_KINDS` | Integrations that the service handles: `webhook,slack`. Empty by default: the old path |
| `ALERT_DELIVERY_URL` | Address of the service |
| `ALERT_DELIVERY_SECRET` | Shared key for signatures. The same as `DELIVERY_SECRET` in the service |

The settings of the service are in `services/delivery/delivery/config.py`.

## Authorship

The original system is the work of Pēteris Caune and contributors (BSD 3-Clause, see `LICENSE`). The code and
documents on this branch were written with the help of an AI assistant, Claude by Anthropic. Commits made
with its help have an `Assisted-by` line.

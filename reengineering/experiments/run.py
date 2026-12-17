"""Fault injection: compares the original monolith with the extracted service.

    python run.py --mode legacy  --repo ../../../hc-base --scenario crash --seed 1
    python run.py --mode service --repo ../..            --scenario crash --seed 1

Needs PostgreSQL (PGHOST, PGPORT, PGUSER) and the dependencies of both parts.
Real processes, a real database, a real HTTP receiver, and SIGKILL.

Scenarios:

* steady:   no faults. What does the extra hop cost?
* crash:    the whole host dies (SIGKILL to every background process), many times
* outage:   the receiver answers 503 for 30 seconds
* slow:     20 receivers hang. How long do the others wait?
* rollback: the delivery service dies for good, and we switch back (service mode only)
"""

from __future__ import annotations

import argparse
import json
import os
import random
import signal
import statistics
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import psycopg

HERE = Path(__file__).resolve().parent
PY = sys.executable
SECRET = "experiment"


class Receiver(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 256

    def __init__(self, port: int, delay: float) -> None:
        self.hits: list[tuple[float, str, int, int]] = []  # time, kind, check, status
        self.delay = delay
        self.outage = (0.0, 0.0)
        super().__init__(("127.0.0.1", port), Handler)


class Handler(BaseHTTPRequestHandler):
    server: Receiver

    def do_POST(self) -> None:
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        _, kind, i = self.path.split("/")
        # Count the message as delivered as soon as it is received in full, even if
        # the sender dies while waiting for the answer. This favors the old design.
        t = time.time()
        if kind == "hang":
            self.server.hits.append((t, kind, int(i), 0))
            time.sleep(300)
            return
        status = 503 if self.server.outage[0] <= t < self.server.outage[1] else 200
        self.server.hits.append((t, kind, int(i), status))
        time.sleep(self.server.delay)
        try:
            self.send_response(status)
            self.send_header("Content-Length", "0")
            self.end_headers()
        except OSError:
            pass  # The client has been killed

    def log_message(self, *args: object) -> None:
        pass


def make_plan(scenario: str) -> list[dict]:
    hook = {"kind": "webhook", "path": "/webhook"}
    if scenario == "slow":
        plan = [{"at": 0, "kind": "webhook", "path": "/hang"} for _ in range(20)]
        for n in range(40):
            # One that moves to the service, and one that stays in the monolith
            plan.append({"at": 2 + n * 0.5, **hook})
            plan.append({"at": 2 + n * 0.5, "kind": "mattermost", "path": "/stays"})
        return plan
    if scenario == "crash":
        # Three channels per check. The monolith notifies them one after another.
        return [{"at": n // 3 * 0.75, "check": n // 3, **hook} for n in range(240)]
    total = {"steady": 240, "outage": 120, "rollback": 160}[scenario]
    return [{"at": n * 0.25, **hook} for n in range(total)]


class System:
    """The system under test: starts, kills and restarts its processes."""

    def __init__(self, args: argparse.Namespace, db: str, log: Path) -> None:
        self.args, self.log = args, log.open("a")
        self.procs: dict[str, subprocess.Popen] = {}
        pg = {k: os.environ[k] for k in ("PGHOST", "PGPORT", "PGUSER")}
        web, api = args.port + 1, args.port + 2
        self.env = os.environ | {
            "DB": "postgres",
            "DB_HOST": pg["PGHOST"],
            "DB_PORT": pg["PGPORT"],
            "DB_USER": pg["PGUSER"],
            "DB_NAME": db,
            "DEBUG": "False",
            "SECRET_KEY": "x",
            "SITE_ROOT": f"http://127.0.0.1:{web}",
            "INTEGRATIONS_ALLOW_PRIVATE_IPS": "True",
            "ALERT_DELIVERY_KINDS": "webhook" if args.mode == "service" else "",
            "ALERT_DELIVERY_URL": f"http://127.0.0.1:{api}",
            "ALERT_DELIVERY_SECRET": SECRET,
        }
        dsn = f"host={pg['PGHOST']} port={pg['PGPORT']} user={pg['PGUSER']}"
        self.service_env = os.environ | {
            "DELIVERY_DSN": f"{dsn} dbname={db}_svc",
            "DELIVERY_SECRET": SECRET,
            "DELIVERY_ALLOW_PRIVATE_IPS": "True",
        }
        repo = Path(args.repo).resolve()
        manage = [PY, str(repo / "manage.py")]
        self.repo, self.manage = repo, manage
        # Ten parallel senders in both modes
        alerts = [*manage, "sendalerts", "--num-workers", "10", "--skip-checks"]
        self.commands = {"sendalerts": (alerts, repo, self.env)}
        if args.mode == "service":
            svc = repo / "services" / "delivery"
            uv = [PY, "-m", "uvicorn", "--factory", "delivery.api:create_app"]
            uv += ["--port", str(api), "--log-level", "warning"]
            relay = [*manage, "relayalerts", "--skip-checks"]
            worker = [PY, "-m", "delivery.worker"]
            self.commands["relay"] = (relay, repo, self.env)
            self.commands["api"] = (uv, svc, self.service_env)
            self.commands["worker"] = (worker, svc, self.service_env)
        self.web = [*manage, "runserver", "--noreload", "--skip-checks", str(web)]

    def start(self, name: str) -> None:
        cmd, cwd, env = self.commands[name]
        self.procs[name] = subprocess.Popen(
            cmd, cwd=cwd, env=env, stdout=self.log, stderr=self.log
        )

    def kill(self, names: list[str], sig: int = signal.SIGKILL) -> None:
        for name in names:
            self.procs[name].send_signal(sig)
        for name in names:
            self.procs[name].wait()

    def manage_cmd(self, *cmd: str, stdin: str | None = None) -> str:
        r = subprocess.run(
            [*self.manage, *cmd],
            cwd=self.repo,
            env=self.env,
            input=stdin,
            text=True,
            capture_output=True,
            check=True,
        )
        return r.stdout


def query(db: str, sql: str) -> int:
    """Run one statement. Return the first column of the first row, if there is one."""

    with psycopg.connect(dbname=db, autocommit=True) as conn:
        cursor = conn.execute(sql)  # type: ignore[arg-type]
        return cursor.fetchone()[0] if cursor.description else 0


def run(args: argparse.Namespace) -> dict:
    rnd = random.Random(args.seed)
    delay_ms = int(args.delay * 1000)
    name = f"exp_{args.scenario}_{args.mode}_{delay_ms}_{args.seed}"
    for db in (name, f"{name}_svc"):
        query("postgres", f"DROP DATABASE IF EXISTS {db} WITH (FORCE)")
        query("postgres", f"CREATE DATABASE {db}")

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    log = out / f"{name}.log"
    log.write_text("")
    system = System(args, name, log)
    system.manage_cmd("migrate", "--skip-checks")

    receiver = Receiver(args.port, delay=args.delay)
    threading.Thread(target=receiver.serve_forever, daemon=True).start()
    web = subprocess.Popen(
        system.web,
        cwd=system.repo,
        env=system.env,
        stdout=system.log,
        stderr=system.log,
    )
    plan = make_plan(args.scenario)
    start = time.time() + 12
    subprocess.run(
        [PY, str(HERE / "seed.py"), str(start), f"http://127.0.0.1:{args.port}"],
        cwd=system.repo,
        env=system.env,
        input=json.dumps(plan),
        text=True,
        check=True,
    )
    for proc in system.commands:
        system.start(proc)
    if time.time() > start:
        raise RuntimeError("Seeding took too long")
    time.sleep(max(0.0, start - time.time()))

    feed = max(item["at"] for item in plan)
    kills, extra = [], {}
    if args.scenario == "outage":
        receiver.outage = (start + 5, start + 35)
    if args.scenario == "crash":
        t = rnd.uniform(4, 8)
        while t < feed:
            time.sleep(max(0.0, start + t - time.time()))
            system.kill(list(system.commands))
            kills.append(round(time.time() - start, 2))
            if args.progress:
                n = len({i for _, _, i, status in receiver.hits if status == 200})
                print(f"[{args.mode:7}] crash {len(kills)}, {n} delivered", flush=True)
            for proc in system.commands:
                system.start(proc)
            t += rnd.uniform(4, 8)
    if args.scenario == "rollback":
        time.sleep(15)
        system.kill(["api", "worker"])
        extra["service_lost_at"] = round(time.time() - start, 1)
        time.sleep(10)
        extra["before_rollback"] = json.loads(
            system.manage_cmd("outboxstatus", "--skip-checks")
        )
        t0 = time.time()
        # The runbook, step by step:
        system.kill(["relay"], signal.SIGTERM)
        system.env["ALERT_DELIVERY_KINDS"] = ""
        system.kill(["sendalerts"], signal.SIGTERM)
        system.start("sendalerts")
        cmd = ["drainoutbox", "--include-unconfirmed", "--skip-checks"]
        extra["drain"] = system.manage_cmd(*cmd).strip()
        extra["rollback_seconds"] = round(time.time() - t0, 1)
        extra["after_rollback"] = json.loads(
            system.manage_cmd("outboxstatus", "--skip-checks")
        )

    # Wait until everything is delivered, or nothing happens any more
    expected = {i for i, item in enumerate(plan) if item["path"] != "/hang"}
    deadline = start + feed + args.wait
    while time.time() < deadline:
        delivered = {i for _, _, i, status in receiver.hits if status == 200}
        if expected <= delivered and time.time() > start + feed:
            # Wait for late duplicates, and until all outcomes are reported back
            time.sleep(5)
            sql = "SELECT count(*) FROM delivery_outboxevent WHERE completed IS NULL"
            if args.mode == "legacy" or query(name, sql) == 0:
                break
        time.sleep(1)

    for proc in system.procs.values():
        proc.kill()
    web.kill()

    ok = [(t, kind, i) for t, kind, i, status in receiver.hits if status == 200]
    first: dict[int, float] = {}
    for t, _, i in ok:
        first.setdefault(i, t - start - plan[i]["at"])
    unprocessed = query(name, "SELECT count(*) FROM api_flip WHERE processed IS NULL")
    sending = query(
        name, "SELECT count(*) FROM api_notification WHERE error = 'Sending'"
    )

    def latency(path: str) -> dict:
        values = sorted(v for i, v in first.items() if plan[i]["path"] == path)
        if len(values) < 2:
            return {}
        cuts = statistics.quantiles(values, n=100, method="inclusive")
        return {
            "n": len(values),
            "p50": round(cuts[49], 2),
            "p95": round(cuts[94], 2),
            "max": round(values[-1], 2),
        }

    return {
        "scenario": args.scenario,
        "mode": args.mode,
        "seed": args.seed,
        "receiver_delay": args.delay,
        "expected": len(expected),
        "delivered": len(expected & first.keys()),
        "lost": len(expected - first.keys()),
        "duplicates": len(ok) - len(first),
        "host_crashes": len(kills),
        "flips_unprocessed": unprocessed,
        "notifications_stuck_in_sending": sending,
        "latency_webhook": latency("/webhook"),
        "latency_stays_in_monolith": latency("/stays"),
        **extra,
    }


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--mode", choices=("legacy", "service"), required=True)
    p.add_argument("--repo", required=True)
    p.add_argument(
        "--scenario",
        choices=("steady", "crash", "outage", "slow", "rollback"),
        required=True,
    )
    p.add_argument("--seed", type=int, default=1)
    p.add_argument("--port", type=int, default=9000)
    p.add_argument("--delay", type=float, default=0.2, help="receiver latency, s")
    p.add_argument("--wait", type=float, default=150)
    p.add_argument("--progress", action="store_true", help="print every crash")
    p.add_argument("--out", default="/tmp/experiments")
    args = p.parse_args()
    result = run(args)
    line = json.dumps(result)
    print(line)
    with (Path(args.out) / "results.jsonl").open("a") as f:
        f.write(line + "\n")


if __name__ == "__main__":
    main()

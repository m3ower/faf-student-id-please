#!/usr/bin/env python3
"""Real-container acceptance of docker-compose.replication.yml (Moderation and Discord DMs).

It starts the shipped Compose chain (docker-compose.yml, docker-compose.owned-broker.yml,
docker-compose.replication.yml) under a unique project name, with only the services this
proof needs and the published service images:
  - Moderation: three PostgreSQL nodes, the failover monitor and moderation-service.
  - Discord DMs: three Redis nodes, three Sentinels and discord-dms-service.

Every credential is generated for the run and never printed; a small generated override
publishes only the two services' private ports on 127.0.0.1. Writes go through each
service's own API: Moderation's penalty-policy API (a configured policy administrator) and
DMs' ShiftStarted callback (its internal credential, as Session's broker delivery would
present it). Primaries are crashed with `docker compose kill`, twice per service.

It never retries an ambiguous write blindly: a Moderation write that may have committed is
repeated with the same natural key, so a second success shows as 409 POLICY_EXISTS; each DMs
attempt is a new event. Results are written as sanitized JSON (no secrets, no logs), and the
project's containers, volumes and networks are removed afterwards.

  python3 scripts/verify_moderation_dms_replication.py --evidence replication-evidence.json
"""

import argparse
import base64
import json
import re
import secrets
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FILES = ["docker-compose.yml", "docker-compose.owned-broker.yml", "docker-compose.replication.yml"]
REQUIRED = re.compile(r"\$\{([A-Z0-9_]+):\?")
MOD_PORT, DMS_PORT = 18087, 18088
PG_NODES = ["moderation-db", "moderation-db-2", "moderation-db-3"]
REDIS_NODES = ["dms-redis", "dms-redis-2", "dms-redis-3"]
SENTINELS = ["dms-redis-sentinel-1", "dms-redis-sentinel-2", "dms-redis-sentinel-3"]
PG_USER = PG_DB = "moderation"
ACTIONS = ["ACCEPT", "REJECT", "FLAG", "BAN"]


def required_variables():
    names = set()
    for name in FILES:
        names.update(REQUIRED.findall((ROOT / name).read_text(encoding="utf-8")))
    return names


def synthetic_env(names, moderation_version, dms_version, public_key_b64, admin):
    """A value for every required variable: distinct generated secrets, the tested images,
    placeholders for images of services this proof never starts."""
    env = {name: secrets.token_urlsafe(36) for name in sorted(names)}
    for name in names:
        if name.endswith("_IMAGE"):
            env[name] = "example.invalid/not-started:never"
    env.update({
        "MODERATION_VERSION": moderation_version, "REPLICATION_MODERATION_VERSION": moderation_version,
        "DMS_VERSION": dms_version, "REPLICATION_DMS_VERSION": dms_version,
        "GATEWAY_JWT_PUBLIC_KEY_B64": public_key_b64,
        "BROKER_CALLER_TOKENS_JSON": "{}",
        "MODERATION_POLICY_ADMINS": admin,
    })
    return env


def public_key_b64(workdir):
    key = Path(workdir) / "player.key"
    subprocess.run(["openssl", "genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:2048", "-out", str(key)],
                   check=True, capture_output=True)
    pem = subprocess.run(["openssl", "pkey", "-in", str(key), "-pubout"], check=True, capture_output=True).stdout
    key.unlink()
    return base64.b64encode(pem).decode()


def secret_values(env):
    return [v for k, v in env.items() if len(v) >= 32 and not k.endswith(("_VERSION", "_IMAGE"))
            and k not in ("GATEWAY_JWT_PUBLIC_KEY_B64", "BROKER_CALLER_TOKENS_JSON", "MODERATION_POLICY_ADMINS")]


class Run:
    def __init__(self, args, workdir):
        self.args = args
        self.project = "modrep-" + uuid.uuid4().hex[:10]
        self.admin = str(uuid.uuid4())
        self.env = synthetic_env(required_variables(), args.moderation_version, args.dms_version,
                                 public_key_b64(workdir), self.admin)
        self.env_file = Path(workdir) / "replication.env"
        self.env_file.write_text("".join(f"{k}={v}\n" for k, v in sorted(self.env.items())), encoding="utf-8")
        self.ports_file = Path(workdir) / "ports.yml"
        self.ports_file.write_text(
            "services:\n"
            f"  moderation-service:\n    ports: [\"127.0.0.1:{MOD_PORT}:8080\"]\n"
            f"  discord-dms-service:\n    ports: [\"127.0.0.1:{DMS_PORT}:8080\"]\n", encoding="utf-8")
        self.checks = []
        self.policy = 0

    # ---------------- plumbing ----------------

    def compose(self, *args, check=True, timeout=600):
        cmd = ["docker", "compose", "-p", self.project, "--project-directory", str(ROOT),
               "--env-file", str(self.env_file)]
        for name in FILES:
            cmd += ["-f", str(ROOT / name)]
        cmd += ["-f", str(self.ports_file), *args]
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        if check and result.returncode != 0:
            # Compose errors name services and variables, never values.
            raise RuntimeError(f"docker compose {args[0]} failed: {result.stderr.strip()[-600:]}")
        return result

    def record(self, name, passed, **details):
        self.checks.append({"check": name, "passed": bool(passed), **details})
        print(("PASS " if passed else "FAIL ") + name + (" " + json.dumps(details) if details else ""), flush=True)

    @staticmethod
    def until(fn, timeout, step=0.5):
        end = time.monotonic() + timeout
        while True:
            try:
                value = fn()
            except Exception:  # a node being down is part of what is tested
                value = None
            if value or time.monotonic() > end:
                return value
            time.sleep(step)

    def http(self, port, method, path, body=None, headers=None):
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data, method=method,
                                     headers={"Content-Type": "application/json", **(headers or {})})
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(req, timeout=10) as resp:
                raw = resp.read()
                return resp.status, json.loads(raw) if raw else None
        except urllib.error.HTTPError as err:
            raw = err.read()
            try:
                return err.code, json.loads(raw) if raw else None
            except ValueError:
                return err.code, None
        except (urllib.error.URLError, ConnectionError, TimeoutError):
            return 0, None

    # ---------------- PostgreSQL ----------------

    def psql(self, node, sql):
        r = self.compose("exec", "-T", node, "psql", "-U", PG_USER, "-d", PG_DB, "-tAc", sql, check=False, timeout=30)
        return r.stdout.strip() if r.returncode == 0 else None

    def pg_role(self, node):
        value = self.psql(node, "SELECT pg_is_in_recovery()")
        return {"f": "primary", "t": "replica"}.get(value)

    def pg_primary(self):
        primaries = [n for n in PG_NODES if self.pg_role(n) == "primary"]
        return primaries[0] if len(primaries) == 1 else None

    def streaming(self, node):
        value = self.psql(node, "SELECT count(*) FROM pg_stat_replication WHERE state = 'streaming'")
        return int(value) if value and value.isdigit() else -1

    def policies_on(self, node):
        value = self.psql(node, "SELECT count(*) FROM penalty_policies")
        return int(value) if value and value.isdigit() else -1

    def next_pair(self):
        pairs = [(e, a) for e in ACTIONS for a in ACTIONS if e != a]
        pair = pairs[self.policy]
        self.policy += 1
        return pair

    @staticmethod
    def outcome(status, body):
        """A status with its contract error code, e.g. "503 DATABASE_UNAVAILABLE"; never a message."""
        error = body.get("error") if isinstance(body, dict) else None
        code = error.get("code") if isinstance(error, dict) else None
        return f"{status} {code}" if code else str(status)

    def write_policy(self, pair, outcomes=None):
        expected, actual = pair
        status, body = self.http(MOD_PORT, "POST", "/api/v1/penalty-policies",
                                 {"expectedAction": expected, "actualAction": actual, "penalty": 10 + self.policy,
                                  "description": "replication acceptance"}, {"X-Player-Id": self.admin})
        if outcomes is not None:
            key = self.outcome(status, body)
            outcomes[key] = outcomes.get(key, 0) + 1
        return status

    def write_through_failover(self, timeout=120):
        """The same natural key until it is stored: 201, or 409 when an attempt that
        looked failed had committed. Returns (seconds, statuses)."""
        pair = self.next_pair()
        started, statuses = time.monotonic(), {}
        while time.monotonic() - started < timeout:
            attempt = time.monotonic()
            status = self.write_policy(pair, statuses)
            self.slowest = max(getattr(self, "slowest", 0), round(time.monotonic() - attempt, 1))
            if status in (201, 409):
                return round(time.monotonic() - started, 1), statuses
            time.sleep(0.5)
        return None, statuses

    def moderation(self):
        self.compose("up", "-d", "--no-deps", "moderation-db")
        primary = self.until(lambda: self.pg_role("moderation-db") == "primary", 120)
        self.compose("up", "-d", "--no-deps", "moderation-db-2", "moderation-db-3", "moderation-db-failover")
        both = self.until(lambda: self.streaming("moderation-db") == 2, 180)
        self.record("moderation: one primary streams to two replicas", primary and both,
                    roles={n: self.pg_role(n) for n in PG_NODES})

        self.compose("up", "-d", "--no-deps", "moderation-service")
        ready = self.until(lambda: self.http(MOD_PORT, "GET", "/health/ready")[0] == 200, 180, 1)
        status = self.write_policy(self.next_pair())
        copies = self.until(lambda: (lambda c: c if all(v == 1 for v in c.values()) else None)(
            {n: self.policies_on(n) for n in PG_NODES}), 30)
        self.record("moderation: a write through the service reaches both replicas",
                    ready and status == 201 and copies, status=status, rowsPerNode=copies)

        written = 1
        for round_no in (1, 2):
            old = self.pg_primary()
            others = [n for n in PG_NODES if n != old]
            self.compose("kill", old)
            down = self.compose("ps", "--status", "running", "--services", check=False).stdout.split()
            self.slowest = 0
            seconds, statuses = self.write_through_failover()
            written += 1 if seconds is not None else 0
            new = self.until(self.pg_primary, 60)
            safe = all(k.split()[0] in ("201", "409", "503") for k in statuses)
            kept = new and self.policies_on(new) >= written
            self.record(f"moderation: failover {round_no} promotes a replica and writes resume",
                        old not in down and seconds is not None and new in others and safe and kept,
                        crashed=old, promoted=new, secondsUntilWriteStored=seconds, statuses=statuses,
                        slowestAttemptSeconds=getattr(self, "slowest", None))
            follower = [n for n in others if n != new][0]
            follows = self.until(lambda: self.streaming(new) >= 1 and self.pg_role(follower) == "replica", 60)
            self.record(f"moderation: failover {round_no} re-points the other replica", follows, replica=follower)

            self.compose("start", old)
            status = self.write_policy(self.next_pair())
            written += 1 if status == 201 else 0
            rejoined = self.until(lambda: self.pg_role(old) == "replica" and self.streaming(new) == 2
                                  and self.policies_on(old) == written, 180, 1)
            self.record(f"moderation: failover {round_no} former primary rejoins as a replica",
                        status == 201 and rejoined, node=old, rows=self.policies_on(old), expected=written)

    # ---------------- Redis ----------------

    def redis(self, node, *cmd):
        r = self.compose("exec", "-T", node, "redis-cli", "--no-auth-warning", *cmd, check=False, timeout=30)
        return r.stdout.strip() if r.returncode == 0 else None

    def sentinel_master(self, sentinel):
        r = self.compose("exec", "-T", sentinel, "sh", "-c",
                         'REDISCLI_AUTH="$SENTINEL_PASSWORD" redis-cli --no-auth-warning -p 26379 '
                         "SENTINEL get-master-addr-by-name dms-redis", check=False, timeout=30)
        lines = r.stdout.split() if r.returncode == 0 else []
        return lines[0] if lines else None

    def sentinel_view(self):
        """Each Sentinel's view of the master: flags, the replicas and Sentinels it knows of."""
        view = {}
        for sentinel in SENTINELS:
            r = self.compose("exec", "-T", sentinel, "sh", "-c",
                             'REDISCLI_AUTH="$SENTINEL_PASSWORD" redis-cli --no-auth-warning -p 26379 '
                             "SENTINEL master dms-redis", check=False, timeout=30)
            lines = r.stdout.split() if r.returncode == 0 else []
            fields = dict(zip(lines[0::2], lines[1::2]))
            view[sentinel] = {k: fields.get(k) for k in ("ip", "flags", "num-slaves", "num-other-sentinels",
                                                        "quorum", "failover-state")}
        return view

    def agreed_master(self):
        masters = {self.sentinel_master(s) for s in SENTINELS}
        return masters.pop() if len(masters) == 1 and None not in masters else None

    def replication_info(self, node):
        info = self.redis(node, "INFO", "replication") or ""
        return dict(line.split(":", 1) for line in info.splitlines() if ":" in line)

    def shift_started(self, event_id=None, session=None):
        event_id, session = event_id or str(uuid.uuid4()), session or str(uuid.uuid4())
        envelope = {"eventId": event_id, "type": "ShiftStarted",
                    "occurredAt": datetime(2026, 12, 1, tzinfo=timezone.utc).isoformat().replace("+00:00", "Z"),
                    "producer": "session-service", "version": 1,
                    "payload": {"sessionId": session, "players": [str(uuid.UUID(int=7))], "rulesetVersion": 1}}
        status, body = self.http(DMS_PORT, "POST", "/internal/v1/chat/shift-started", envelope,
                                 {"Authorization": "Bearer " + self.env["DMS_INTERNAL_TOKEN"],
                                  "X-Service-Name": "session-service"})
        return status, (body or {}).get("status"), event_id, session, self.outcome(status, body)

    def has_session(self, node, session):
        return self.redis(node, "EXISTS", "dms:channels:" + session) == "1"

    def dms(self):
        self.compose("up", "-d", "--no-deps", "dms-redis")
        self.until(lambda: self.redis("dms-redis", "PING") == "PONG", 120)
        self.compose("up", "-d", "--no-deps", "dms-redis-2", "dms-redis-3", *SENTINELS)
        two = self.until(lambda: self.replication_info("dms-redis").get("connected_slaves") == "2", 120)
        agreed = self.until(lambda: self.agreed_master() == "dms-redis", 120)
        known = self.until(lambda: all(v.get("num-other-sentinels") == "2" and v.get("num-slaves") == "2"
                                       for v in self.sentinel_view().values()), 60)
        self.record("dms: one master replicates to two replicas and three Sentinels agree on it",
                    two and agreed and known, master=self.agreed_master(), sentinels=self.sentinel_view())

        self.compose("up", "-d", "--no-deps", "discord-dms-service")
        ready = self.until(lambda: self.http(DMS_PORT, "GET", "/health/ready")[0] == 200, 180, 1)
        status, outcome, first_event, first_session, _ = self.shift_started()
        copies = self.until(lambda: all(self.has_session(n, first_session) for n in REDIS_NODES[1:]), 30)
        self.record("dms: a write through the service reaches both replicas",
                    ready and status == 200 and outcome == "PROCESSED" and copies, status=status, outcome=outcome)

        for round_no in (1, 2):
            old = self.agreed_master()
            others = [n for n in REDIS_NODES if n != old]
            self.compose("kill", old)
            started, statuses, stored, dumped = time.monotonic(), {}, None, False
            while time.monotonic() - started < 90:
                if self.args.diagnose_dms and not dumped and time.monotonic() - started > 25:
                    # Still stalled: every goroutine's stack goes to the service's log (SIGQUIT
                    # makes a Go process print them and exit). Diagnostics only.
                    self.compose("kill", "-s", "QUIT", "discord-dms-service", check=False)
                    dumped = True
                    time.sleep(2)
                    raise RuntimeError("DMs goroutines dumped for diagnosis")
                status, outcome, _, session, key = self.shift_started()
                statuses[key] = statuses.get(key, 0) + 1
                if status == 200 and outcome == "PROCESSED":
                    stored = session
                    break
                time.sleep(0.5)
            seconds = round(time.monotonic() - started, 1) if stored else None
            new = self.until(lambda: (lambda m: m if m in others else None)(self.agreed_master()), 60)
            # The first event's receipt survived on the new master: a repeat is a duplicate.
            repeat = self.shift_started(first_event, first_session)
            self.record(f"dms: failover {round_no} elects a replica and writes resume",
                        stored and new and repeat[0] == 200 and repeat[1] == "DUPLICATE"
                        and all(k.split()[0] in ("200", "503") for k in statuses),
                        crashed=old, elected=new, secondsUntilWriteStored=seconds, statuses=statuses,
                        repeatOfFirstEvent=repeat[1], sentinels=self.sentinel_view())

            self.compose("start", old)
            rejoined = self.until(lambda: (lambda i: i.get("role") == "slave" and i.get("master_host") == new
                                           and i.get("master_link_status") == "up")(self.replication_info(old))
                                  and self.has_session(old, stored), 90, 1)
            self.record(f"dms: failover {round_no} former master rejoins as a replica", rejoined, node=old)

    # ---------------- evidence ----------------

    def images(self):
        out = {}
        for ref in (f"meow3r/student-id-moderation-service:{self.args.moderation_version}",
                    f"meow3r/student-id-discord-dms-service:{self.args.dms_version}",
                    "postgres:16-alpine", "redis:7.4-alpine"):
            r = subprocess.run(["docker", "image", "inspect", ref, "--format",
                                '{{json .RepoDigests}}|{{index .Config.Labels "org.opencontainers.image.revision"}}'],
                               capture_output=True, text=True)
            if r.returncode == 0:
                digests, _, revision = r.stdout.strip().partition("|")
                out[ref] = {"digests": json.loads(digests), "revision": revision if revision != "<no value>" else None}
        return out

    def diagnostics(self, path):
        """Log tails of the replication services, every generated credential redacted."""
        services = ["moderation-service", "moderation-db-failover", *PG_NODES, "discord-dms-service",
                    *REDIS_NODES, *SENTINELS]
        tail = "4000" if self.args.diagnose_dms else "250"
        logs = self.compose("logs", "--no-color", "--tail", tail, *services, check=False, timeout=120)
        text = logs.stdout + logs.stderr
        for value in secret_values(self.env):
            text = text.replace(value, "[redacted]")
        Path(path).write_text(text, encoding="utf-8")

    def secret_scan(self):
        logs = self.compose("logs", "--no-color", check=False, timeout=120)
        text = logs.stdout + logs.stderr
        leaked = sum(1 for value in secret_values(self.env) if value in text)
        self.record("no generated credential appears in any container log", leaked == 0 and len(text) > 0,
                    credentialsChecked=len(secret_values(self.env)), logBytes=len(text))


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--moderation-version", default="lab3-0.13.2")
    parser.add_argument("--dms-version", default="lab3-0.13.0")
    parser.add_argument("--evidence", default="replication-evidence.json")
    parser.add_argument("--diagnostics", default="replication-diagnostics.log",
                        help="written when a check fails: redacted log tails")
    parser.add_argument("--diagnose-dms", action="store_true",
                        help="dump DMs' goroutines 25 s into the first failover, then stop")
    parser.add_argument("--keep", action="store_true", help="leave the project running for inspection")
    args = parser.parse_args()

    with tempfile.TemporaryDirectory(prefix="modrep-") as workdir:
        run = Run(args, workdir)
        print(f"project {run.project}", flush=True)
        started = time.monotonic()
        try:
            run.compose("config", "--quiet")
            run.compose("pull", "--quiet", "moderation-db", "moderation-service", "dms-redis", "discord-dms-service",
                        timeout=900)
            run.moderation()
            run.dms()
            run.secret_scan()
        except Exception as err:  # recorded, never a traceback holding values
            run.record("the run completed", False, error=type(err).__name__ + ": " + str(err)[:400])
        finally:
            evidence = {"project": run.project, "startedAt": datetime.now(timezone.utc).isoformat(),
                        "seconds": round(time.monotonic() - started), "composeFiles": FILES,
                        "images": run.images(), "checks": run.checks,
                        "passed": sum(c["passed"] for c in run.checks), "total": len(run.checks)}
            if not all(c["passed"] for c in run.checks):
                run.diagnostics(args.diagnostics)
            if not args.keep:
                run.compose("down", "-v", "--remove-orphans", check=False, timeout=300)
            Path(args.evidence).write_text(json.dumps(evidence, indent=2), encoding="utf-8")
        ok = run.checks and all(c["passed"] for c in run.checks)
        print(f"{evidence['passed']}/{evidence['total']} checks passed", flush=True)
        return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())

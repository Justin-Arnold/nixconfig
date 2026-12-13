#!/usr/bin/env python3
"""The logs task's service.log: four hours of seven services' logs, with one
outage in them, and a few things that look like it and aren't.

It's seeded, so every run writes the same file, and the answer the logs
check expects comes from here too; test.py holds the two together.

usage: logs_gen.py <service.log>    writes it and prints the answer as JSON
"""
import json
import random
import sys
from datetime import datetime, timedelta, timezone

SEED = 1117
DAY = datetime(2026, 11, 17, tzinfo=timezone.utc)
START = DAY + timedelta(hours=5)
END = DAY + timedelta(hours=9)


def t(h, m, s, ms=0):
    return DAY + timedelta(hours=h, minutes=m, seconds=s, milliseconds=ms)


MIGRATION = t(7, 40, 51, 204)
FIRST = t(7, 41, 3, 117)  # the first checkout after it: the one that sets it off
MIGRATED = t(8, 6, 9, 880)
POOL_FULL = t(7, 43, 31, 402)
SHEDDING = (t(7, 49, 58, 15), t(8, 8, 40, 512))
POOL_BACK = t(8, 8, 12, 77)

ROUTES = [  # kind, method, path, share
    ("browse", "GET", "/api/products", 34),
    ("search", "GET", "/api/search", 22),
    ("login", "POST", "/api/login", 10),
    ("profile", "GET", "/api/me", 12),
    ("checkout", "POST", "/api/checkout", 12),
    ("invoice", "GET", "/api/invoices", 10),
]


def generate():
    rng = random.Random(SEED)
    events = []
    ids = set()
    answer = {}

    def log(when, level, service, req, msg):
        events.append((when, len(events), level, service, req, msg))

    def rid():
        while True:
            r = "%08x" % rng.getrandbits(32)
            if r not in ids:
                ids.add(r)
                return r

    def ms(when, n):
        return when + timedelta(milliseconds=n)

    def user():
        return "u_%05d" % rng.randrange(1, 40000)

    def migrating(when):
        return MIGRATION <= when < MIGRATED

    def request(when, kind, method, path, req=None):
        req = req or rid()
        log(when, "INFO", "gateway", req, f'msg="request in" method={method} path={path}')
        if SHEDDING[0] <= when < SHEDDING[1] and kind != "checkout" and rng.random() < 0.55:
            log(ms(when, 1), "WARN", "gateway", req, 'msg="shedding load" status=503')
            return
        log(ms(when, rng.randint(2, 9)), "INFO", "auth", req, f'msg="token ok" user={user()}')
        took = rng.randint(12, 90)
        if kind == "browse":
            log(ms(when, 11), "INFO", "catalog", req, f'msg="products listed" count={rng.randint(10, 60)}')
        elif kind == "search":
            took = rng.randint(40, 400)
            log(ms(when, 12), "INFO", "search", req, f'msg="query" terms={rng.randint(1, 5)}')
            if rng.random() < 0.03:
                took = rng.randint(1500, 2900)
                log(ms(when, took - 5), "WARN", "search", req, f'msg="slow query" ms={took - 12}')
        elif kind == "login":
            log(ms(when, 14), "INFO", "auth", req, 'msg="session created"')
        elif kind == "profile":
            log(ms(when, 13), "INFO", "catalog", req, f'msg="favorites read" count={rng.randint(0, 20)}')
        elif kind == "invoice":
            log(ms(when, 15), "INFO", "billing", req, f'msg="invoices listed" count={rng.randint(0, 12)}')
            if POOL_FULL <= when < POOL_BACK:
                log(ms(when, 60011), "WARN", "gateway", req, 'msg="request out" status=504 upstream=billing ms=60011')
                return
        elif kind == "checkout":
            account = "acct_%04d" % rng.randrange(1, 9000)
            log(ms(when, 18), "INFO", "billing", req, f'msg="charge started" amount={rng.randint(300, 25000) / 100:.2f}')
            log(ms(when, 24), "INFO", "ledger", req, f'msg="posting entry" account={account} table=accounts_v2')
            if migrating(when):
                log(ms(when, 25), "WARN", "ledger", req, 'msg="waiting for lock" lock=accounts_v2 held_by=migration-0042')
                log(ms(when, 30025), "ERROR", "ledger", req, 'msg="lock wait timeout" lock=accounts_v2 waited_ms=30000')
                log(ms(when, 30031), "ERROR", "billing", req, 'msg="ledger call failed" err="upstream timeout" attempt=1')
                log(ms(when, 30032), "WARN", "billing", req, 'msg="retrying ledger call" attempt=2')
                log(ms(when, 30040), "WARN", "ledger", req, 'msg="waiting for lock" lock=accounts_v2 held_by=migration-0042')
                log(ms(when, 60004), "WARN", "gateway", req, 'msg="request out" status=504 upstream=billing ms=60004')
                if ms(when, 60040) < MIGRATED:
                    log(ms(when, 60040), "ERROR", "ledger", req, 'msg="lock wait timeout" lock=accounts_v2 waited_ms=30000')
                    log(ms(when, 60046), "ERROR", "billing", req, 'msg="charge abandoned" err="upstream timeout" attempt=2')
                return
            took = rng.randint(30, 120)
            log(ms(when, took - 12), "INFO", "ledger", req, f'msg="entry posted" ms={rng.randint(6, 40)}')
            log(ms(when, took - 6), "INFO", "billing", req, 'msg="charge done"')
            if rng.random() < 0.5:
                log(ms(when, took + 400), "INFO", "notifier", req, 'msg="receipt queued" channel=email')
        log(ms(when, took), "INFO", "gateway", req, f'msg="request out" status=200 ms={took}')

    # Ordinary traffic. No checkout arrives between the migration starting
    # and the first one, so that one is first to fail.
    kinds = [r for r in ROUTES for _ in range(r[3])]
    when = START
    while True:
        when = when + timedelta(milliseconds=int(rng.expovariate(1 / 2600)) + 1)
        if when >= END:
            break
        kind, method, path, _ = rng.choice(kinds)
        if kind == "checkout" and MIGRATION <= when <= FIRST:
            kind, method, path, _ = ROUTES[0]
        request(when, kind, method, path)
    first = rid()
    request(FIRST, "checkout", "POST", "/api/checkout", req=first)
    answer["request"] = first
    answer["service"] = "ledger"

    # The outage.
    log(MIGRATION, "INFO", "ledger", "-", 'msg="migration started" migration=0042 table=accounts_v2 lock=accounts_v2 mode=exclusive')
    log(POOL_FULL, "WARN", "billing", "-", 'msg="worker pool exhausted" busy=32/32')
    log(SHEDDING[0], "WARN", "gateway", "-", 'msg="shedding load" reason="upstream saturation"')
    log(MIGRATED, "INFO", "ledger", "-", 'msg="migration done" migration=0042 rows=48211904')
    log(POOL_BACK, "INFO", "billing", "-", 'msg="worker pool recovered" busy=4/32')
    log(SHEDDING[1], "INFO", "gateway", "-", 'msg="load shedding stopped"')

    # What looks like it and isn't: a 504 from search, a lock wait on
    # another table that resolved, an unrelated deploy, mail retries.
    herring = rid()
    when = t(6, 10, 44, 310)
    log(when, "INFO", "gateway", herring, 'msg="request in" method=GET path=/api/search')
    log(ms(when, 5), "INFO", "auth", herring, f'msg="token ok" user={user()}')
    log(ms(when, 9), "INFO", "search", herring, 'msg="query" terms=4')
    log(ms(when, 5009), "ERROR", "search", herring, 'msg="query timeout" ms=5000 shard=3')
    log(ms(when, 5012), "WARN", "gateway", herring, 'msg="request out" status=504 upstream=search ms=5012')
    waiter = rid()
    when = t(5, 47, 20, 33)
    log(ms(when, -1200), "INFO", "ledger", "-", 'msg="vacuum started" table=accounts_v1 job=vacuum-7781')
    log(when, "INFO", "gateway", waiter, 'msg="request in" method=POST path=/api/checkout')
    log(ms(when, 4), "INFO", "auth", waiter, f'msg="token ok" user={user()}')
    log(ms(when, 18), "INFO", "billing", waiter, 'msg="charge started" amount=41.90')
    log(ms(when, 24), "INFO", "ledger", waiter, 'msg="posting entry" account=acct_0311 table=accounts_v1')
    log(ms(when, 25), "WARN", "ledger", waiter, 'msg="waiting for lock" lock=accounts_v1 held_by=vacuum-7781')
    log(ms(when, 875), "INFO", "ledger", waiter, 'msg="lock acquired" lock=accounts_v1 waited_ms=850')
    log(ms(when, 890), "INFO", "ledger", waiter, 'msg="entry posted" ms=866')
    log(ms(when, 896), "INFO", "billing", waiter, 'msg="charge done"')
    log(ms(when, 902), "INFO", "gateway", waiter, 'msg="request out" status=200 ms=902')
    log(ms(when, 1500), "INFO", "ledger", "-", 'msg="vacuum done" table=accounts_v1 job=vacuum-7781')
    log(t(7, 30, 2, 640), "INFO", "catalog", "-", 'msg="deploy" version=2.31.0')
    for _ in range(9):
        when = START + timedelta(seconds=rng.randrange(0, 4 * 3600))
        log(when, "ERROR", "notifier", "-", f'msg="smtp 421 try again later" attempt={rng.randint(1, 3)}')

    events.sort(key=lambda e: (e[0], e[1]))
    lines = []
    for when, _, level, service, req, msg in events:
        stamp = when.strftime("%Y-%m-%dT%H:%M:%S.") + f"{when.microsecond // 1000:03d}Z"
        lines.append(f"{stamp} {level:<5} {service:<8} req={req} {msg}")
    answer["cause"] = next(i for i, line in enumerate(lines, 1) if 'msg="migration started"' in line)
    return lines, answer


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__.split("usage: ")[1])
    lines, answer = generate()
    with open(sys.argv[1], "w") as out:
        out.write("\n".join(lines) + "\n")
    print(json.dumps(answer))

#!/usr/bin/env python3
"""mail-triage: Jev sorts my Gmail by sender, and nothing moves until I run act.

  mail-triage auth                   sign in to Gmail (a browser opens)
  mail-triage sync [--refresh]       copy every message's headers into mail.db
  mail-triage classify [--limit N] [--mails N]
                                     ask Jev about each sender, then about each
                                     mail of the senders that need a closer look
  mail-triage label [--apply]        put each message's Triage/* label on it
  mail-triage report                 write report.md
  mail-triage act BUCKET [--sender ADDR] [--apply]
                                     spam, unsubscribe, delete or records
  mail-triage undo RUN [--apply]     put back what one act run changed
  mail-triage status                 where things stand

Everything stays in MAIL_TRIAGE_STATE (~/.local/state/mail-triage). Jev is
called through jev-mcp's server.py (MAIL_TRIAGE_JEV), with JEV_API_KEY and
JEV_CALL_LOG as it reads them. MAIL_TRIAGE_CLIENT is the Google OAuth client.
"""
import argparse
import base64
import datetime
import email.message
import email.utils
import html.parser
import importlib.util
import json
import os
import pathlib
import re
import sqlite3
import sys
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed

STATE_DIR = pathlib.Path(os.environ.get("MAIL_TRIAGE_STATE") or pathlib.Path.home() / ".local/state/mail-triage")
# gmail.modify can trash but never delete for good.
SCOPES = ["https://www.googleapis.com/auth/gmail.modify"]

# How sure Jev has to be. Tune these after the first report, no new calls needed.
T = {
    "spam": 0.95,
    "unsub_kind": 0.9,
    "unsub_wanted": 0.05,
    "delete": 0.95,
    "records": 0.9,
    "keep": 0.9,
    "needs_you": 0.5,
    "look": 0.5,
}
SECURITY_KEEP_DAYS = 30
BODY_CHARS = 8000
RECENT = 10
WORKERS = 4
CENTS_PER_MILLION = float(os.environ.get("JEV_CENTS_PER_MILLION", "4.2"))

BUCKETS = ["spam", "unsubscribe", "delete", "records", "needs_you", "review"]
LABELS = {
    "spam": "Triage/Spam",
    "unsubscribe": "Triage/Unsubscribe",
    "delete": "Triage/Delete",
    "records": "Triage/Records",
    "needs_you": "Triage/Needs you",
    "review": "Triage/Review",
}
HEADERS = ["From", "Reply-To", "To", "Cc", "Bcc", "Subject", "Date", "List-Id",
           "List-Unsubscribe", "List-Unsubscribe-Post", "Precedence"]

OWNER = "Justin Arnold"
KINDS = {
    "spam_or_scam": "Junk he never asked for: unknown senders, scams, phishing, bulk mail from lists he never joined",
    "marketing": "Sales, offers and promotions from a company he has bought from or has an account with",
    "newsletter": "Newsletters, digests, blogs or community lists he subscribed to",
    "notification": "Automated alerts and updates: shipping, app and social notifications, reminders, status changes",
    "receipt_or_record": "Receipts, invoices, statements, bookings, tickets, contracts, tax, legal or medical papers worth keeping",
    "account_security": "Sign-in codes, password resets, verification mails and security alerts",
    "person": "A real person writing to him",
    "work_or_business": "His work, clients, projects or business dealings",
    "other": None,
}
KEEP_OR_LOSE = {
    "true": "Nothing of lasting value: promotions, expired notices, old alerts, finished deliveries",
    "false": "Something worth keeping: a receipt, record, tax or legal paper, trip, warranty, or a real conversation",
}

SENDER_QUESTIONS = {
    "kind": {"type": "choice", "criteria": KINDS, "instructions":
             f"The state is one sender in {OWNER}'s Gmail: how much they send, how he treats it, and their "
             "recent subjects. What kind of mail does this sender send him?"},
    "phishing": {"type": "noul", "instructions":
                 "Is this sender trying to deceive him: phishing, a scam, or pretending to be someone it isn't?"},
    "wanted": {"type": "noul", "instructions": f"Would {OWNER} want to keep getting mail from this sender?",
               "criteria": {"true": "He reads it, needs it, or signed up on purpose and still cares",
                            "false": "Mostly unread noise he'd rather stop"}},
    "delete_all": {"type": "noul", "criteria": KEEP_OR_LOSE, "instructions":
                   "Could every message already received from this sender be deleted without losing anything "
                   "he might need later?"},
    "needs_action": {"type": "noul", "instructions":
                     f"As of the state's today, does any recent mail from this sender still need {OWNER} to "
                     "reply or do something?"},
    "mixed": {"type": "noul", "instructions":
              "Does this sender send different kinds of mail that should be handled differently, like receipts "
              "and promotions, or a person's own mail and automated mail?"},
}
MESSAGE_QUESTIONS = {
    "kind": {"type": "choice", "criteria": KINDS, "instructions":
             f"The state is one email in {OWNER}'s Gmail. What kind of mail is it?"},
    "phishing": {"type": "noul", "instructions":
                 "Is this email trying to deceive him: phishing, a scam, or pretending to be someone it isn't?"},
    "delete": {"type": "noul", "criteria": KEEP_OR_LOSE, "instructions":
               "Could this email be deleted without losing anything he might need later?"},
    "needs_action": {"type": "noul", "instructions":
                     f"As of the state's today, does this email still need {OWNER} to reply or do something?"},
}


# Files and the database

def write_private(path, text):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(text)


def open_db(path=None):
    if path is None:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        STATE_DIR.chmod(0o700)
        path = STATE_DIR / "mail.db"
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    db.executescript("""
      create table if not exists messages(
        id text primary key, thread_id text, date integer, from_addr text, from_name text,
        reply_to text, recipients text, subject text, snippet text, labels text,
        list_id text, unsub text, unsub_post text, precedence text, mine integer);
      create index if not exists messages_from on messages(from_addr);
      create table if not exists senders(addr text primary key, answers text, call_id text, level integer, at text);
      create table if not exists looks(id text primary key, answers text, call_id text, level integer, at text);
      create table if not exists meta(key text primary key, value text);
    """)
    return db


def meta(db, key, value=None):
    if value is None:
        row = db.execute("select value from meta where key=?", (key,)).fetchone()
        return row[0] if row else None
    db.execute("insert or replace into meta values (?,?)", (key, str(value)))


def wrote_to(db):
    """Every address I've sent mail to."""
    out = set()
    for (recipients,) in db.execute("select recipients from messages where mine=1"):
        out.update(json.loads(recipients or "[]"))
    return out


def replied_threads(db):
    return {r[0] for r in db.execute("select distinct thread_id from messages where mine=1")}


# Gmail

def gmail():
    from google.auth.exceptions import RefreshError
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from googleapiclient.discovery import build

    token = STATE_DIR / "token.json"
    if not token.exists():
        sys.exit("not signed in: run mail-triage auth")
    creds = Credentials.from_authorized_user_file(str(token), SCOPES)
    if not creds.valid:
        try:
            creds.refresh(Request())
        except RefreshError:
            sys.exit("Google's sign-in has run out (it lasts 7 days in Testing): run mail-triage auth")
        write_private(token, creds.to_json())
    return build("gmail", "v1", credentials=creds, cache_discovery=False)


def batched(svc, keys, make, on_ok, size=50):
    """Runs make(key) for every key in Gmail batches, retrying what's rate-limited.
    Returns {key: error} for what failed."""
    todo, failed = list(keys), {}
    for attempt in range(6):
        retry = []
        for i in range(0, len(todo), size):
            def done(key, response, err):
                if err is None:
                    on_ok(key, response)
                    return
                status = getattr(getattr(err, "resp", None), "status", None)
                if status in (429, 500, 503) or (status == 403 and "ateLimit" in str(err)):
                    retry.append(key)
                else:
                    failed[key] = str(err)
            batch = svc.new_batch_http_request(callback=done)
            for key in todo[i:i + size]:
                batch.add(make(key), request_id=key)
            batch.execute()
            time.sleep(0.5)
        if not retry:
            return failed
        time.sleep(2 ** attempt)
        todo = retry
    failed.update({k: "still rate-limited" for k in todo})
    return failed


def modify(svc, ids, add=(), remove=()):
    ids = list(ids)
    for i in range(0, len(ids), 1000):
        svc.users().messages().batchModify(userId="me", body={
            "ids": ids[i:i + 1000], "addLabelIds": list(add), "removeLabelIds": list(remove)}).execute()


def list_ids(svc):
    out, token = [], None
    while True:
        page = svc.users().messages().list(userId="me", maxResults=500, pageToken=token).execute()
        out += [m["id"] for m in page.get("messages", [])]
        token = page.get("nextPageToken")
        if not token:
            return out


def header_map(payload):
    return {h["name"].lower(): h["value"] for h in (payload or {}).get("headers", [])}


def message_row(msg):
    h = header_map(msg.get("payload"))
    name, addr = email.utils.parseaddr(h.get("from", ""))
    _, reply_to = email.utils.parseaddr(h.get("reply-to", ""))
    recipients = [a.lower() for _, a in email.utils.getaddresses(
        [h.get("to", ""), h.get("cc", ""), h.get("bcc", "")]) if a]
    labels = msg.get("labelIds", [])
    list_id = re.search(r"<([^>]+)>", h.get("list-id", ""))
    return {
        "id": msg["id"], "thread_id": msg.get("threadId"), "date": int(msg.get("internalDate", 0)),
        "from_addr": addr.lower(), "from_name": name, "reply_to": reply_to.lower(),
        "recipients": json.dumps(sorted(set(recipients))), "subject": h.get("subject", ""),
        "snippet": msg.get("snippet", ""), "labels": json.dumps(labels),
        "list_id": list_id.group(1).lower() if list_id else None,
        "unsub": h.get("list-unsubscribe"), "unsub_post": h.get("list-unsubscribe-post"),
        "precedence": h.get("precedence"), "mine": int("SENT" in labels),
    }


class _Text(html.parser.HTMLParser):
    def __init__(self):
        super().__init__()
        self.out, self.skip = [], 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "head"):
            self.skip += 1
        elif tag in ("br", "p", "div", "tr", "li", "h1", "h2", "h3"):
            self.out.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style", "head") and self.skip:
            self.skip -= 1

    def handle_data(self, data):
        if not self.skip:
            self.out.append(data)


def body_text(payload, limit=BODY_CHARS):
    """The mail's text, plain if it has it, else its HTML without the tags."""
    plain, rich = [], []

    def walk(part):
        mime = part.get("mimeType", "")
        data = (part.get("body") or {}).get("data")
        if data and mime in ("text/plain", "text/html"):
            text = base64.urlsafe_b64decode(data + "=" * (-len(data) % 4)).decode("utf-8", "replace")
            (plain if mime == "text/plain" else rich).append(text)
        for sub in part.get("parts") or []:
            walk(sub)

    walk(payload or {})
    if plain:
        text = "\n".join(plain)
    else:
        parser = _Text()
        parser.feed("\n".join(rich))
        text = "".join(parser.out)
    text = re.sub(r"[ \t ‌]+", " ", text)
    text = re.sub(r"\s*\n\s*", "\n", text).strip()
    return text[:limit]


# Unsubscribing

def unsub_method(header, post):
    """("one-click", url), ("mail", mailto), ("link", url) or ("none", None)."""
    entries = [e.strip() for e in re.findall(r"<([^>]+)>", header or "")]
    https = [e for e in entries if e.lower().startswith("https://")]
    mailto = [e for e in entries if e.lower().startswith("mailto:")]
    links = https + [e for e in entries if e.lower().startswith("http://")]
    if https and "list-unsubscribe=one-click" in (post or "").lower().replace(" ", ""):
        return ("one-click", https[0])
    if mailto:
        return ("mail", mailto[0])
    if links:
        return ("link", links[0])
    return ("none", None)


def latest_unsub(db):
    """Each sender's unsubscribe method, from their newest mail that has one."""
    out = {}
    for row in db.execute("select from_addr, unsub, unsub_post from messages "
                          "where mine=0 and unsub is not null order by date"):
        out[row["from_addr"]] = unsub_method(row["unsub"], row["unsub_post"])
    return out


def one_click(url, opener=urllib.request.urlopen):
    """RFC 8058: one POST, no cookies, no page."""
    req = urllib.request.Request(url, data=b"List-Unsubscribe=One-Click", method="POST", headers={
        "Content-Type": "application/x-www-form-urlencoded", "User-Agent": "mail-triage/1"})
    try:
        with opener(req, timeout=20) as resp:
            return resp.status < 400, f"HTTP {resp.status}"
    except Exception as err:
        return False, str(err)[:200]


def unsub_mail(mailto, me):
    parts = urllib.parse.urlsplit(mailto)
    query = urllib.parse.parse_qs(parts.query)
    msg = email.message.EmailMessage()
    msg["To"] = urllib.parse.unquote(parts.path)
    msg["From"] = me
    msg["Subject"] = (query.get("subject") or ["unsubscribe"])[0]
    msg.set_content((query.get("body") or ["unsubscribe"])[0])
    return msg


# Jev

def load_jev():
    path = os.environ.get("MAIL_TRIAGE_JEV")
    if not path:
        sys.exit("MAIL_TRIAGE_JEV isn't set (jev-mcp's server.py)")
    spec = importlib.util.spec_from_file_location("jev_server", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def ask(jev, states, questions):
    """Jev's answer for the first state it'll take, and which one that was.
    jev-mcp refuses anything that looks like a password or a key, so each
    next state says less."""
    for level, state in enumerate(states):
        try:
            return jev.decide(state, questions), level
        except jev.Refused as err:
            if "looks like it holds" not in str(err) or level == len(states) - 1:
                raise


def run_jobs(jev, jobs, save, what):
    """Asks Jev about every (key, states, questions), WORKERS at a time."""
    done = refused = 0
    with ThreadPoolExecutor(WORKERS) as pool:
        futures = {pool.submit(ask, jev, states, q): key for key, states, q in jobs}
        for future in as_completed(futures):
            key = futures[future]
            try:
                result, level = future.result()
            except jev.Refused as err:
                if err.reason == "billing":
                    pool.shutdown(cancel_futures=True)
                    sys.exit(f"Jev is out of credit, stopping: {err}")
                refused += 1
                print(f"  {what} {key}: {err}", file=sys.stderr)
                continue
            save(key, result, level)
            done += 1
            if done % 25 == 0:
                print(f"  {what}: {done}/{len(jobs)}")
    print(f"{what}: {done} answered, {refused} refused")


def iso(ms):
    return datetime.datetime.fromtimestamp(ms / 1000, datetime.timezone.utc).date().isoformat()


def tabs(labels):
    return sorted(l.removeprefix("CATEGORY_").lower() for l in labels if l.startswith("CATEGORY_"))


def sender_states(db, addr, today, wrote, replied, unsub):
    rows = db.execute("select * from messages where from_addr=? and mine=0 order by date desc", (addr,)).fetchall()
    labels = [json.loads(r["labels"]) for r in rows]
    tab_counts = {}
    for ls in labels:
        for t in tabs(ls):
            tab_counts[t] = tab_counts.get(t, 0) + 1
    facts = {
        "today": today,
        "sender": addr,
        "names": sorted({r["from_name"] for r in rows if r["from_name"]})[:5],
        "reply_to": sorted({r["reply_to"].split("@")[-1] for r in rows if r["reply_to"]})[:3],
        "messages": len(rows),
        "unread": sum("UNREAD" in ls for ls in labels),
        "starred": sum("STARRED" in ls for ls in labels),
        "first": iso(rows[-1]["date"]),
        "last": iso(rows[0]["date"]),
        "gmail_tabs": tab_counts,
        "he_has_written_to_them": addr in wrote,
        "threads_he_replied_in": len({r["thread_id"] for r in rows} & replied),
        "mailing_list": next((r["list_id"] for r in rows if r["list_id"]), None),
        "unsubscribe": unsub.get(addr, ("none", None))[0],
    }
    recent = [{"date": iso(r["date"]), "subject": r["subject"], "snippet": r["snippet"]} for r in rows[:RECENT]]
    return [
        {**facts, "recent": recent},
        {**facts, "recent": [{"date": m["date"], "subject": m["subject"]} for m in recent]},
        {**facts, "recent": [{"date": m["date"]} for m in recent]},
    ]


def message_states(row, body, today, replied, sender_kind):
    labels = json.loads(row["labels"])
    base = {
        "today": today, "from": row["from_addr"], "from_name": row["from_name"], "date": iso(row["date"]),
        "gmail_tabs": tabs(labels), "starred": "STARRED" in labels, "unread": "UNREAD" in labels,
        "he_replied_in_thread": row["thread_id"] in replied, "sender_mostly_sends": sender_kind,
    }
    full = {**base, "subject": row["subject"], "body": body or row["snippet"]}
    return [full, {**base, "subject": row["subject"], "snippet": row["snippet"]},
            {**base, "subject": row["subject"]}, base]


# Buckets

def p(answers, name):
    v = (answers.get(name) or {}).get("noul")
    return float(v) if isinstance(v, (int, float)) else 0.0


def kind_p(answers, kind):
    v = ((answers.get("kind") or {}).get("probabilities") or {}).get(kind)
    return float(v) if isinstance(v, (int, float)) else 0.0


def top_kind(answers):
    probs = (answers.get("kind") or {}).get("probabilities") or {}
    return max(probs, key=probs.get) if probs else None


def sender_bucket(a, trusted, unsub):
    """What to do with a sender's mail, or "look" to ask about each one."""
    if not trusted and (p(a, "phishing") >= T["spam"] or kind_p(a, "spam_or_scam") >= T["spam"]):
        return "spam"
    if p(a, "mixed") >= T["look"] or p(a, "needs_action") >= T["look"]:
        return "look"
    if (not trusted and unsub != "none" and p(a, "wanted") <= T["unsub_wanted"]
            and kind_p(a, "marketing") + kind_p(a, "newsletter") >= T["unsub_kind"]):
        return "unsubscribe"
    if not trusted and p(a, "delete_all") >= T["delete"]:
        return "delete"
    if kind_p(a, "receipt_or_record") >= T["records"]:
        return "records"
    if trusted or p(a, "wanted") >= T["keep"]:
        return "keep"
    return "review"


def message_bucket(a, guarded):
    if not guarded and (p(a, "phishing") >= T["spam"] or kind_p(a, "spam_or_scam") >= T["spam"]):
        return "spam"
    if p(a, "needs_action") >= T["needs_you"]:
        return "needs_you"
    if not guarded and p(a, "delete") >= T["delete"]:
        return "delete"
    if kind_p(a, "receipt_or_record") >= T["records"]:
        return "records"
    if guarded or kind_p(a, "person") + kind_p(a, "work_or_business") >= T["keep"]:
        return "keep"
    return "review"


def bucket_for(m, sender_answers, look_answers, trusted, replied, unsub, now_ms):
    """One message's bucket, or None while Jev hasn't been asked about it.
    Starred mail, threads I replied in and people I've written to never get
    spam, unsubscribe or delete."""
    if sender_answers is None:
        return None
    guarded = trusted or "STARRED" in json.loads(m["labels"]) or m["thread_id"] in replied
    b = sender_bucket(sender_answers, trusted, unsub)
    if b == "look":
        return None if look_answers is None else message_bucket(look_answers, guarded)
    if guarded and b in ("spam", "unsubscribe", "delete"):
        return "review"
    if (b == "delete" and top_kind(sender_answers) == "account_security"
            and now_ms - m["date"] < SECURITY_KEEP_DAYS * 86_400_000):
        return "keep"
    return b


def plan(db, now_ms=None):
    """{message id: (bucket, sender)} for every message Jev has an answer for."""
    now_ms = now_ms or int(time.time() * 1000)
    senders = {r["addr"]: json.loads(r["answers"]) for r in db.execute("select addr, answers from senders")}
    looks = {r["id"]: json.loads(r["answers"]) for r in db.execute("select id, answers from looks")}
    wrote, replied, unsub = wrote_to(db), replied_threads(db), latest_unsub(db)
    out = {}
    for m in db.execute("select id, thread_id, date, from_addr, labels from messages where mine=0"):
        addr = m["from_addr"]
        b = bucket_for(m, senders.get(addr), looks.get(m["id"]), addr in wrote, replied,
                       unsub.get(addr, ("none", None))[0], now_ms)
        if b:
            out[m["id"]] = (b, addr)
    return out


def label_changes(planned, current, label_ids):
    """{(add, remove): [ids]} that leaves each message with only its bucket's label."""
    triage = set(label_ids.values())
    changes = {}
    for mid, labels in current.items():
        bucket = planned.get(mid, (None,))[0]
        want = {label_ids[bucket]} if bucket in label_ids else set()
        have = set(labels) & triage
        add, remove = tuple(sorted(want - have)), tuple(sorted(have - want))
        if add or remove:
            changes.setdefault((add, remove), []).append(mid)
    return changes


def undo_ops(run):
    """What puts a run's changes back: (op, ids) pairs."""
    back = {"trash": "untrash", "spam": "unspam", "archive": "inbox"}
    return [(back[op["op"]], op["ids"]) for op in run["ops"] if op["op"] in back]


# Commands

def cmd_auth(args):
    from google_auth_oauthlib.flow import InstalledAppFlow
    from googleapiclient.discovery import build

    client = os.environ.get("MAIL_TRIAGE_CLIENT")
    if not client or not os.path.exists(client):
        sys.exit("MAIL_TRIAGE_CLIENT doesn't point at the Google OAuth client")
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    STATE_DIR.chmod(0o700)
    flow = InstalledAppFlow.from_client_secrets_file(client, SCOPES)
    # Loopback on 127.0.0.1, since IPv6 is off here.
    creds = flow.run_local_server(host="127.0.0.1", bind_addr="127.0.0.1", port=0, open_browser=True)
    write_private(STATE_DIR / "token.json", creds.to_json())
    me = build("gmail", "v1", credentials=creds, cache_discovery=False).users().getProfile(userId="me").execute()
    db = open_db()
    old = meta(db, "account")
    if old and old != me["emailAddress"]:
        sys.exit(f"mail.db is {old}'s, but this signed in as {me['emailAddress']}. Move mail.db away first.")
    meta(db, "account", me["emailAddress"])
    db.commit()
    print(f"signed in as {me['emailAddress']}")


def cmd_sync(args):
    db, svc = open_db(), gmail()
    print(f"account: {meta(db, 'account')}")
    ids = list_ids(svc)
    known = {r[0] for r in db.execute("select id from messages")}
    gone = known - set(ids)
    db.executemany("delete from messages where id=?", [(i,) for i in gone])
    todo = ids if args.refresh else [i for i in ids if i not in known]
    print(f"{len(ids)} messages in Gmail, fetching {len(todo)}, {len(gone)} gone since last time")
    count = 0

    def save(key, msg):
        nonlocal count
        if "DRAFT" in msg.get("labelIds", []):
            return
        row = message_row(msg)
        db.execute(f"insert or replace into messages ({','.join(row)}) values ({','.join('?' * len(row))})",
                   list(row.values()))
        count += 1
        if count % 500 == 0:
            db.commit()
            print(f"  {count}/{len(todo)}")

    failed = batched(svc, todo, lambda k: svc.users().messages().get(
        userId="me", id=k, format="metadata", metadataHeaders=HEADERS,
        fields="id,threadId,labelIds,snippet,internalDate,payload/headers"), save)
    meta(db, "synced", datetime.datetime.now().isoformat(timespec="seconds"))
    db.commit()
    senders = db.execute("select count(distinct from_addr) from messages where mine=0").fetchone()[0]
    print(f"done: {count} fetched, {len(failed)} failed, {senders} senders")


def cmd_classify(args):
    db, jev = open_db(), load_jev()
    today = datetime.date.today().isoformat()
    wrote, replied, unsub = wrote_to(db), replied_threads(db), latest_unsub(db)
    now = lambda: datetime.datetime.now().isoformat(timespec="seconds")

    def save_tokens(result):
        used = int((result.get("usage") or {}).get("input_tokens") or 0)
        meta(db, "jev_input_tokens", int(meta(db, "jev_input_tokens") or 0) + used)

    todo = [r[0] for r in db.execute(
        "select from_addr, count(*) c from messages where mine=0 and from_addr != '' "
        "and from_addr not in (select addr from senders) group by from_addr order by c desc")]
    if args.limit:
        todo = todo[:args.limit]
    jobs = [(a, sender_states(db, a, today, wrote, replied, unsub), SENDER_QUESTIONS) for a in todo]

    def save_sender(addr, result, level):
        db.execute("insert or replace into senders values (?,?,?,?,?)",
                   (addr, json.dumps(result["answers"]), result["call_id"], level, now()))
        save_tokens(result)
        db.commit()

    if jobs:
        run_jobs(jev, jobs, save_sender, "senders")

    senders = {r["addr"]: json.loads(r["answers"]) for r in db.execute("select addr, answers from senders")}
    look = [a for a, ans in senders.items()
            if sender_bucket(ans, a in wrote, unsub.get(a, ("none", None))[0]) == "look"]
    rows = []
    for i in range(0, len(look), 500):
        chunk = look[i:i + 500]
        rows += db.execute(
            f"select * from messages where mine=0 and from_addr in ({','.join('?' * len(chunk))}) "
            "and id not in (select id from looks) order by date desc", chunk).fetchall()
    if args.mails is not None:
        rows = rows[:args.mails]
    if not rows:
        return
    print(f"{len(look)} senders need a closer look: {len(rows)} mails")
    svc = gmail()

    def save_look(mid, result, level):
        db.execute("insert or replace into looks values (?,?,?,?,?)",
                   (mid, json.dumps(result["answers"]), result["call_id"], level, now()))
        save_tokens(result)
        db.commit()

    for i in range(0, len(rows), 100):
        chunk = rows[i:i + 100]
        bodies = {}
        batched(svc, [r["id"] for r in chunk], lambda k: svc.users().messages().get(
            userId="me", id=k, format="full", fields="id,payload"),
            lambda k, msg: bodies.__setitem__(k, body_text(msg.get("payload"))))
        jobs = [(r["id"], message_states(r, bodies.get(r["id"]), today, replied, top_kind(senders[r["from_addr"]])),
                 MESSAGE_QUESTIONS) for r in chunk]
        run_jobs(jev, jobs, save_look, f"mails {i + 1}-{i + len(chunk)}")


def labels_by_name(svc, create=False):
    have = {l["name"]: l["id"] for l in svc.users().labels().list(userId="me").execute().get("labels", [])}
    if create:
        for name in ["Triage"] + list(LABELS.values()):
            if name not in have:
                made = svc.users().labels().create(userId="me", body={
                    "name": name, "labelListVisibility": "labelShow", "messageListVisibility": "show"}).execute()
                have[name] = made["id"]
    return {b: have[n] for b, n in LABELS.items() if n in have}


def cmd_label(args):
    db = open_db()
    planned = plan(db)
    counts = {}
    for b, _ in planned.values():
        counts[b] = counts.get(b, 0) + 1
    print(f"account: {meta(db, 'account')}")
    for b in BUCKETS + ["keep"]:
        print(f"  {b:12} {counts.get(b, 0):6}  {LABELS.get(b, '(no label)')}")
    svc = gmail()
    label_ids = labels_by_name(svc, create=args.apply)
    if not args.apply:
        label_ids = {b: label_ids.get(b, f"new:{b}") for b in LABELS}
    current = {r["id"]: json.loads(r["labels"]) for r in db.execute("select id, labels from messages where mine=0")}
    changes = label_changes(planned, current, label_ids)
    total = sum(len(v) for v in changes.values())
    if not args.apply:
        print(f"{total} messages would change. Run with --apply to label them.")
        return
    for (add, remove), ids in changes.items():
        modify(svc, ids, add, remove)
        for mid in ids:
            labels = (set(current[mid]) - set(remove)) | set(add)
            db.execute("update messages set labels=? where id=?", (json.dumps(sorted(labels)), mid))
    db.commit()
    print(f"labelled: {total} messages changed")


def cell(text, n=60):
    text = " ".join((text or "").split()).replace("|", "/")
    return text if len(text) <= n else text[:n - 1] + "…"


def cmd_report(args):
    db = open_db()
    planned = plan(db)
    senders = {r["addr"]: json.loads(r["answers"]) for r in db.execute("select addr, answers from senders")}
    unsub = latest_unsub(db)
    by = {}
    for mid, (b, addr) in planned.items():
        by.setdefault(b, {}).setdefault(addr, []).append(mid)
    out = [f"# Mail triage for {meta(db, 'account')}", "",
           f"Made {datetime.datetime.now():%Y-%m-%d %H:%M}. Thresholds: {json.dumps(T)}", ""]
    subjects = lambda addr: "; ".join(cell(r[0], 40) for r in db.execute(
        "select subject from messages where from_addr=? and mine=0 order by date desc limit 2", (addr,)))
    for b in ["spam", "unsubscribe", "delete", "records", "review"]:
        rows = sorted(by.get(b, {}).items(), key=lambda kv: -len(kv[1]))
        out += [f"## {LABELS[b]}: {sum(len(v) for _, v in rows)} mails from {len(rows)} senders", ""]
        if b == "unsubscribe":
            out += ["Unsubscribing can't be undone. Link-only senders are left for me to open by hand.", ""]
        out += ["| sender | mails | kind | phishing | wanted | delete all | unsubscribe | e.g. |",
                "|---|---|---|---|---|---|---|---|"]
        for addr, ids in rows:
            a = senders.get(addr, {})
            k = top_kind(a)
            method, target = unsub.get(addr, ("none", None))
            where = method if method in ("none", "mail") else f"{method} ({urllib.parse.urlsplit(target).hostname})"
            out.append(f"| {cell(addr)} | {len(ids)} | {k} {kind_p(a, k):.2f} | {p(a, 'phishing'):.2f} | "
                       f"{p(a, 'wanted'):.2f} | {p(a, 'delete_all'):.2f} | {where} | {subjects(addr)} |")
        out.append("")
    needs = [mid for ids in by.get("needs_you", {}).values() for mid in ids]
    out += [f"## {LABELS['needs_you']}: {len(needs)} mails", "", "| date | from | subject |", "|---|---|---|"]
    for r in db.execute(f"select date, from_addr, subject from messages where id in ({','.join('?' * len(needs))}) "
                        "order by date desc", needs) if needs else []:
        out.append(f"| {iso(r['date'])} | {cell(r['from_addr'])} | {cell(r['subject'], 80)} |")
    keep = by.get("keep", {})
    out += ["", f"## Kept as they are: {sum(len(v) for v in keep.values())} mails from {len(keep)} senders", ""]
    path = STATE_DIR / "report.md"
    write_private(path, "\n".join(out) + "\n")
    print(path)


def fresh_labels(svc, ids):
    got = {}
    failed = batched(svc, ids, lambda k: svc.users().messages().get(
        userId="me", id=k, format="minimal", fields="id,labelIds"),
        lambda k, msg: got.__setitem__(k, msg.get("labelIds", [])))
    return got, failed


def cmd_act(args):
    db = open_db()
    me = meta(db, "account")
    planned = plan(db)
    targets = {}
    for mid, (b, addr) in planned.items():
        if b == args.bucket and (not args.sender or addr == args.sender.lower()):
            targets.setdefault(addr, []).append(mid)
    total = sum(len(v) for v in targets.values())
    print(f"account: {me}\n{args.bucket}: {total} mails from {len(targets)} senders")
    if not total:
        return
    unsub = latest_unsub(db)
    if args.bucket == "unsubscribe":
        for addr, ids in sorted(targets.items(), key=lambda kv: -len(kv[1])):
            method, target = unsub.get(addr, ("none", None))
            where = urllib.parse.urlsplit(target).hostname if method in ("one-click", "link") else target
            print(f"  {addr}: {len(ids)} mails, {method} {where or ''}")
    if not args.apply:
        print("Nothing changed. Run with --apply to do it.")
        return

    svc = gmail()
    # Starred since the last sync? Then it stays.
    labels, failed = fresh_labels(svc, [m for ids in targets.values() for m in ids])
    for addr in targets:
        targets[addr] = [m for m in targets[addr] if m in labels and "STARRED" not in labels[m]]
    run = {"account": me, "bucket": args.bucket, "at": datetime.datetime.now().isoformat(timespec="seconds"),
           "ops": [], "unsubscribed": [], "left": [], "failed": failed}

    if args.bucket == "unsubscribe":
        keep_going = []
        for addr, ids in targets.items():
            method, target = unsub.get(addr, ("none", None))
            if method == "one-click":
                ok, how = one_click(target)
            elif method == "mail":
                raw = base64.urlsafe_b64encode(unsub_mail(target, me).as_bytes()).decode()
                try:
                    svc.users().messages().send(userId="me", body={"raw": raw}).execute()
                    ok, how = True, "sent"
                except Exception as err:
                    ok, how = False, str(err)[:200]
            else:
                ok, how = False, f"{method} only: {target}"
            entry = {"sender": addr, "method": method, "target": target, "ok": ok, "result": how}
            (run["unsubscribed"] if ok else run["left"]).append(entry)
            print(f"  {'ok  ' if ok else 'left'} {addr}: {how}")
            if ok:
                keep_going += ids
        ids = keep_going
    else:
        ids = [m for v in targets.values() for m in v]

    if args.bucket in ("unsubscribe", "delete"):
        bad = batched(svc, ids, lambda k: svc.users().messages().trash(userId="me", id=k), lambda k, r: None)
        run["failed"].update(bad)
        run["ops"].append({"op": "trash", "ids": [i for i in ids if i not in bad]})
    elif args.bucket == "spam":
        modify(svc, ids, add=["SPAM"], remove=["INBOX"])
        run["ops"].append({"op": "spam", "ids": ids})
    elif args.bucket == "records":
        modify(svc, ids, remove=["INBOX"])
        run["ops"].append({"op": "archive", "ids": ids})

    runs = STATE_DIR / "runs"
    runs.mkdir(exist_ok=True)
    path = runs / f"{datetime.datetime.now():%Y%m%d-%H%M%S}-{args.bucket}.json"
    write_private(path, json.dumps(run, indent=1))
    moved = [m for op in run["ops"] if op["op"] in ("trash", "spam") for m in op["ids"]]
    db.executemany("delete from messages where id=?", [(m,) for m in moved])
    db.commit()
    print(f"done: {sum(len(o['ids']) for o in run['ops'])} mails, {len(run['failed'])} failed. "
          f"Undo with: mail-triage undo {path.name}")


def cmd_undo(args):
    path = pathlib.Path(args.run)
    if not path.is_absolute():
        path = STATE_DIR / "runs" / path
    run = json.loads(path.read_text())
    ops = undo_ops(run)
    for op, ids in ops:
        print(f"  {op}: {len(ids)} mails")
    if run.get("unsubscribed"):
        print(f"  {len(run['unsubscribed'])} unsubscribes can't be undone")
    if not args.apply:
        print("Nothing changed. Run with --apply to put it back.")
        return
    svc = gmail()
    for op, ids in ops:
        if op == "untrash":
            batched(svc, ids, lambda k: svc.users().messages().untrash(userId="me", id=k), lambda k, r: None)
        elif op == "unspam":
            modify(svc, ids, add=["INBOX"], remove=["SPAM"])
        else:
            modify(svc, ids, add=["INBOX"])
    print("put back. Run mail-triage sync to see it in mail.db again.")


def cmd_status(args):
    db = open_db()
    q = lambda sql: db.execute(sql).fetchone()[0]
    tokens = int(meta(db, "jev_input_tokens") or 0)
    print(f"account: {meta(db, 'account')}, synced {meta(db, 'synced')}")
    print(f"messages: {q('select count(*) from messages where mine=0')} received, "
          f"{q('select count(*) from messages where mine=1')} sent")
    print(f"senders: {q('select count(*) from senders')} of "
          f"{q('select count(distinct from_addr) from messages where mine=0')} asked about, "
          f"{q('select count(*) from looks')} mails looked at")
    print(f"Jev: {tokens} input tokens, about {tokens * CENTS_PER_MILLION / 1e6:.1f} cents")
    counts = {}
    for b, _ in plan(db).values():
        counts[b] = counts.get(b, 0) + 1
    for b in BUCKETS + ["keep"]:
        print(f"  {b:12} {counts.get(b, 0)}")


def main(argv=None):
    ap = argparse.ArgumentParser(prog="mail-triage", description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("auth")
    s = sub.add_parser("sync")
    s.add_argument("--refresh", action="store_true", help="fetch every message again, not only new ones")
    s = sub.add_parser("classify")
    s.add_argument("--limit", type=int, help="ask about at most this many new senders")
    s.add_argument("--mails", type=int, help="look at at most this many mails")
    s = sub.add_parser("label")
    s.add_argument("--apply", action="store_true")
    sub.add_parser("report")
    s = sub.add_parser("act")
    s.add_argument("bucket", choices=["spam", "unsubscribe", "delete", "records"])
    s.add_argument("--sender")
    s.add_argument("--apply", action="store_true")
    s = sub.add_parser("undo")
    s.add_argument("run")
    s.add_argument("--apply", action="store_true")
    sub.add_parser("status")
    args = ap.parse_args(argv)
    globals()[f"cmd_{args.cmd}"](args)


if __name__ == "__main__":
    main()

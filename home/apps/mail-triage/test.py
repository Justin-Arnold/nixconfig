#!/usr/bin/env python3
"""Tests mail-triage without Gmail: parsing, the buckets and their guards,
labels, undo, unsubscribing, and Jev through jev-mcp against a fake server.

usage: test.py <mail_triage.py> <jev-mcp server.py>
"""
import base64
import contextlib
import importlib.util
import io
import json
import os
import pathlib
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TOOL, SERVER = map(pathlib.Path, sys.argv[1:3])
TMP = pathlib.Path(tempfile.mkdtemp())
failures = []


def check(what, ok):
    print(("ok   " if ok else "FAIL ") + what)
    if not ok:
        failures.append(what)


class Fake:
    mode, requests, posts = "ok", [], []


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_POST(self):
        data = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        if self.path == "/unsub":
            Fake.posts.append({"body": data, "type": self.headers.get("Content-Type"),
                               "cookie": self.headers.get("Cookie")})
            return self.reply(200, {})
        body = json.loads(data)
        Fake.requests.append(body)
        if Fake.mode == "billing":
            return self.reply(402, {"error": "insufficient credits"})
        answers = {}
        for name, q in body["questions"].items():
            if q["type"] == "noul":
                answers[name] = {"type": "noul", "noul": 0.91}
            else:
                options = list(q["criteria"])
                answers[name] = {"type": "choice", "choice": options[0], "confidence": 0.8,
                                 "probabilities": {o: (0.8 if i == 0 else 0.2 / (len(options) - 1))
                                                   for i, o in enumerate(options)}}
        self.reply(200, {"model": body["model"], "answers": answers, "usage": {"input_tokens": 100}})

    def reply(self, code, obj):
        data = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
threading.Thread(target=httpd.serve_forever, daemon=True).start()
BASE = f"http://127.0.0.1:{httpd.server_address[1]}"

os.environ.update({"JEV_API_KEY": "jev-test-key", "JEV_BASE_URL": BASE + "/v1", "JEV_DEADLINE": "10",
                   "MAIL_TRIAGE_STATE": str(TMP / "state"), "MAIL_TRIAGE_JEV": str(SERVER)})
spec = importlib.util.spec_from_file_location("mail_triage", TOOL)
mt = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mt)
jev = mt.load_jev()

# Unsubscribe headers
cases = {
    "one-click with https and the Post header": (
        ("<mailto:u@list.example?subject=stop>, <https://list.example/u/1>", "List-Unsubscribe=One-Click"),
        ("one-click", "https://list.example/u/1")),
    "mailto when there's no Post header": (
        ("<https://list.example/u/1>, <mailto:u@list.example>", None), ("mail", "mailto:u@list.example")),
    "a link only": (("<https://list.example/u/1>", None), ("link", "https://list.example/u/1")),
    "plain http is never one-click": (("<http://list.example/u>", "List-Unsubscribe=One-Click"),
                                      ("link", "http://list.example/u")),
    "no header": ((None, None), ("none", None)),
}
for what, (given, want) in cases.items():
    check(f"unsubscribe: {what}", mt.unsub_method(*given) == want)

ok, how = mt.one_click(BASE + "/unsub")
post = Fake.posts[-1] if Fake.posts else {}
check("one-click sends the RFC 8058 body as a form, with no cookies",
      ok and post.get("body") == b"List-Unsubscribe=One-Click"
      and post.get("type") == "application/x-www-form-urlencoded" and post.get("cookie") is None)
check("a failed one-click comes back as not ok", mt.one_click("http://127.0.0.1:1/x")[0] is False)

msg = mt.unsub_mail("mailto:leave%2Bme@list.example?subject=Remove%20me&body=please", "me@example.com")
check("an unsubscribe mail takes the address, subject and body from the mailto",
      msg["To"] == "leave+me@list.example" and msg["Subject"] == "Remove me"
      and msg["From"] == "me@example.com" and msg.get_content().strip() == "please")
check("an unsubscribe mail without a subject says unsubscribe",
      mt.unsub_mail("mailto:x@list.example", "me@example.com")["Subject"] == "unsubscribe")

# Bodies
b64 = lambda s: base64.urlsafe_b64encode(s.encode()).decode().rstrip("=")
plain = {"mimeType": "multipart/alternative", "parts": [
    {"mimeType": "text/plain", "body": {"data": b64("Hi Justin,\n\n  see you  Friday")}},
    {"mimeType": "text/html", "body": {"data": b64("<p>Hi</p>")}}]}
rich = {"mimeType": "text/html", "body": {"data": b64(
    "<html><head><style>p{}</style></head><body><p>Your order</p><script>x()</script><p>shipped</p></body></html>")}}
check("a body prefers the plain part", mt.body_text(plain) == "Hi Justin,\nsee you Friday")
check("an HTML body loses its tags, styles and scripts", mt.body_text(rich) == "Your order\nshipped")
check("a body is capped", len(mt.body_text({"mimeType": "text/plain", "body": {"data": b64("x" * 9000)}})) == 8000)

row = mt.message_row({"id": "m1", "threadId": "t1", "internalDate": "1700000000000", "snippet": "s",
                      "labelIds": ["INBOX", "CATEGORY_PROMOTIONS"], "payload": {"headers": [
                          {"name": "From", "value": "Shop <Deals@Shop.Example>"},
                          {"name": "To", "value": "me@example.com"},
                          {"name": "List-Id", "value": "Deals <deals.shop.example>"},
                          {"name": "List-Unsubscribe", "value": "<https://shop.example/u>"}]}})
check("a message row has the sender lowercased, the list id and the header",
      row["from_addr"] == "deals@shop.example" and row["from_name"] == "Shop"
      and row["list_id"] == "deals.shop.example" and row["unsub"] == "<https://shop.example/u>"
      and row["mine"] == 0)

# A mailbox
DAY = 86_400_000
NOW = 1_800_000_000_000
db = mt.open_db(TMP / "test.db")


def add(mid, sender, labels, thread=None, mine=False, days_ago=100, unsub=None, post=None, to=()):
    r = {"id": mid, "thread_id": thread or mid, "date": NOW - days_ago * DAY, "from_addr": sender,
         "from_name": sender.split("@")[0], "reply_to": "", "recipients": json.dumps(list(to)),
         "subject": f"subject {mid}", "snippet": f"snippet {mid}", "labels": json.dumps(labels),
         "list_id": None, "unsub": unsub, "unsub_post": post, "precedence": None, "mine": int(mine)}
    db.execute(f"insert into messages ({','.join(r)}) values ({','.join('?' * len(r))})", list(r.values()))


add("s1", "me@example.com", ["SENT"], thread="t-friend", mine=True, to=["friend@example.com"])
add("f1", "friend@example.com", ["INBOX"], thread="t-friend")
add("n1", "news@shop.example", ["INBOX", "UNREAD", "CATEGORY_PROMOTIONS"],
    unsub="<https://shop.example/u>", post="List-Unsubscribe=One-Click")
add("n2", "news@shop.example", ["INBOX", "STARRED"])
add("x1", "scam@bad.example", ["INBOX"])
add("c1", "codes@bank.example", ["INBOX"], days_ago=3)
add("c2", "codes@bank.example", ["INBOX"], days_ago=90)
add("m1", "orders@store.example", ["INBOX"])
add("m2", "orders@store.example", ["INBOX"])
db.commit()

check("the people I've written to", mt.wrote_to(db) == {"friend@example.com"})
check("the threads I've replied in", mt.replied_threads(db) == {"t-friend"})
states = mt.sender_states(db, "news@shop.example", "2027-01-15", set(), set(), mt.latest_unsub(db))
check("a sender's state counts their mail and how I treat it",
      states[0]["messages"] == 2 and states[0]["unread"] == 1 and states[0]["starred"] == 1
      and states[0]["gmail_tabs"] == {"promotions": 1} and states[0]["unsubscribe"] == "one-click")
check("each next sender state says less",
      "snippet" in states[0]["recent"][0] and "snippet" not in states[1]["recent"][0]
      and "subject" in states[1]["recent"][0] and "subject" not in states[2]["recent"][0])


def noul(**v):
    return {k: {"type": "noul", "noul": x} for k, x in v.items()}


def kind(name, prob=0.97):
    return {"kind": {"type": "choice", "choice": name, "probabilities": {name: prob}}}


spam = {**kind("spam_or_scam"), **noul(phishing=0.99)}
promo = {**kind("marketing"), **noul(phishing=0.01, wanted=0.02, delete_all=0.99, needs_action=0.01, mixed=0.02)}
codes = {**kind("account_security"), **noul(phishing=0.01, wanted=0.5, delete_all=0.98, needs_action=0.1, mixed=0.1)}
person = {**kind("person"), **noul(phishing=0.01, wanted=0.99, delete_all=0.01, needs_action=0.2, mixed=0.1)}
mixed = {**kind("receipt_or_record", 0.5), **noul(mixed=0.9)}

check("a scam is spam", mt.sender_bucket(spam, False, "none") == "spam")
check("someone I've written to is never spam", mt.sender_bucket(spam, True, "none") != "spam")
check("unwanted marketing with a header is unsubscribe", mt.sender_bucket(promo, False, "one-click") == "unsubscribe")
check("unwanted marketing without a header is delete", mt.sender_bucket(promo, False, "none") == "delete")
check("a mixed sender gets a closer look", mt.sender_bucket(mixed, False, "none") == "look")
check("a wanted person is kept", mt.sender_bucket(person, True, "none") == "keep")
check("unsure is review", mt.sender_bucket({**kind("other", 0.4), **noul(wanted=0.5)}, False, "none") == "review")

for sender, answers in [("scam@bad.example", spam), ("news@shop.example", promo), ("codes@bank.example", codes),
                        ("friend@example.com", person), ("orders@store.example", mixed)]:
    db.execute("insert into senders values (?,?,?,?,?)", (sender, json.dumps(answers), "c", 0, "t"))
db.execute("insert into looks values (?,?,?,?,?)",
           ("m1", json.dumps({**kind("receipt_or_record"), **noul(delete=0.1, needs_action=0.1)}), "c", 0, "t"))
db.commit()
planned = mt.plan(db, NOW)
check("the scam's mail is spam", planned.get("x1") == ("spam", "scam@bad.example"))
check("unwanted marketing is unsubscribe", planned.get("n1", (None,))[0] == "unsubscribe")
check("starred mail is never unsubscribed or deleted", planned.get("n2", (None,))[0] == "review")
check("old sign-in codes go, and this month's stay",
      planned.get("c2", (None,))[0] == "delete" and planned.get("c1", (None,))[0] == "keep")
check("a person I've written to is kept", planned.get("f1", (None,))[0] == "keep")
check("a mixed sender's mail goes by its own answer",
      planned.get("m1", (None,))[0] == "records" and "m2" not in planned)
check("my own mail is never planned", "s1" not in planned)

ids = {"spam": "L1", "review": "L2", "delete": "L3"}
changes = mt.label_changes({"a": ("spam", "x"), "b": ("delete", "y"), "c": ("keep", "z")},
                           {"a": ["INBOX"], "b": ["INBOX", "L2"], "c": ["L1"], "d": ["INBOX"]}, ids)
check("labels: add the bucket's, take off the old one, leave the rest",
      changes == {(("L1",), ()): ["a"], (("L3",), ("L2",)): ["b"], ((), ("L1",)): ["c"]})
check("undo puts back trash, spam and archive",
      mt.undo_ops({"ops": [{"op": "trash", "ids": ["a"]}, {"op": "spam", "ids": ["b"]},
                           {"op": "archive", "ids": ["c"]}]}) == [("untrash", ["a"]), ("unspam", ["b"]), ("inbox", ["c"])])

# Jev
for name, qs in [("sender", mt.SENDER_QUESTIONS), ("message", mt.MESSAGE_QUESTIONS)]:
    try:
        jev.check_questions(qs)
        jev.check_secrets({"questions": qs})
        check(f"the {name} questions pass jev-mcp's checks", True)
    except jev.Refused as err:
        check(f"the {name} questions pass jev-mcp's checks ({err})", False)

Fake.requests.clear()
result, level = mt.ask(jev, states, mt.SENDER_QUESTIONS)
check("a sender's call sends the fullest state and every question",
      level == 0 and Fake.requests[-1]["state"] == states[0]
      and set(Fake.requests[-1]["questions"]) == set(mt.SENDER_QUESTIONS)
      and set(result["answers"]) == set(mt.SENDER_QUESTIONS))

leaky = [dict(states[0], recent=[{"snippet": "your password: hunter2hunter2"}]), states[1]]
Fake.requests.clear()
_, level = mt.ask(jev, leaky, mt.SENDER_QUESTIONS)
check("a state that looks like it holds a password is never sent, and the next one is",
      level == 1 and len(Fake.requests) == 1 and "hunter2" not in json.dumps(Fake.requests))

saved = []
with contextlib.redirect_stdout(io.StringIO()):
    mt.run_jobs(jev, [(f"k{i}", states, mt.SENDER_QUESTIONS) for i in range(6)],
                lambda k, r, lv: saved.append(k), "senders")
check("run_jobs saves every answer", sorted(saved) == [f"k{i}" for i in range(6)])

Fake.mode = "billing"
try:
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        mt.run_jobs(jev, [("k", states, mt.SENDER_QUESTIONS)], lambda *a: None, "senders")
    check("out of Jev credit stops the run", False)
except SystemExit as err:
    check("out of Jev credit stops the run", "out of credit" in str(err))
Fake.mode = "ok"

out = io.StringIO()
with contextlib.redirect_stdout(out):
    mt.main(["status"])
check("status runs on an empty mailbox", "messages: 0 received" in out.getvalue())
state = TMP / "state"
check("the state folder is mine only", (state.stat().st_mode & 0o077) == 0)

httpd.shutdown()
print(f"\n{len(failures)} failed" if failures else "\nall passed")
sys.exit(1 if failures else 0)

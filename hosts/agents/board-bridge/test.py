#!/usr/bin/env python3
"""Runs board-bridge.py's core and its Telegram adapter against fakes.

The fake Paperclip keeps what the bridge relies on from 2026.1023.0: the
company list, agents, open issues and their interactions, pending
approvals, and the respond, accept, reject, approve and reject calls, and
from 2026.1207 the heartbeat runs and an agent's wakeup, and it fails any
call outside the bridge's ROUTES. The fake Telegram API keeps
sendMessage, editMessageText, answerCallbackQuery and getUpdates' shape.
The core sends to every channel that's on. Telegram is the only one now,
so the core's tests add a second fake channel, "Second", to check that
every copy stays in step.

The tests check what goes out and once only, what each kind of item looks
like, every kind of answer, toggles, text answers, cards of several
questions answered with one Submit, answers given in Paperclip, items that
are cancelled, that only Justin's presses in a DM
count, that a failed read finishes nothing, that a restart doesn't send
again, and that no key or token is ever in an error. Then that a review
Paperclip forgot to wake gets its agent woken, once, after a grace period
and again if Paperclip skips it, and that one with a run going, one its
agent already ran on, or one waiting on Justin or a person is left alone.

From 2026.1207 the fake also keeps a run, its log, an issue's comments,
resolving a recovery action and an attachment's content, for Paperclip's
holds, status messages and a card's images. The tests check that a hold is
cleared only in the narrow case, waits while a card is pending, and is left
to Justin when its run wrote a log (Paperclip's own notices don't count),
left comments, wasn't Paperclip's, ran long or isn't the board's to clear;
that a hold on a review is cleared only when it's on the reviewer's own run,
stopped as it handed the issue on, with the writer run since, left in review
with the reviewer woken straight after, and given to Justin after three
clears of the same run; that a status message goes once,
quietly, is edited as the phase changes, pings once when the issue is ready
to land or held, and is dropped once done; and that a card's images go
just before it as an album, through Telegram as photos or as files.

usage: test.py <board-bridge.py>
"""
import asyncio
import copy
import datetime
import email.parser
import email.policy
import importlib.util
import json
import logging
import pathlib
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

spec = importlib.util.spec_from_file_location("board_bridge", sys.argv[1])
bb = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bb)
logging.basicConfig(level=logging.CRITICAL)

COMPANY = "22222222-2222-4222-8222-222222222222"
RESEARCHER = "33333333-3333-4333-8333-333333333333"
REVIEWER = "44444444-4444-4444-8444-444444444444"
CODEX = "55555555-5555-4555-8555-555555555555"
DESIGNER = "66666666-6666-4666-8666-666666666666"
COORDINATOR = "77777777-7777-4777-8777-777777777777"
JUSTIN = "PvlTULy2DLQ5Az4TV62TC17Ow7faG18f"
JUSTIN_TG = 1111
failures = []


def check(what, ok):
    print(("ok   " if ok else "FAIL ") + what)
    if not ok:
        failures.append(what)


def uid(n):
    return f"{n:08x}-0000-4000-8000-000000000000"


class FakePaperclip:
    def __init__(self):
        self.issues = {}
        self.interactions = {}
        self.approvals = {}
        self.runs = []
        self.wakes = []
        self.wake_answers = []
        self.calls = []
        self.down = False
        # Runs by id with their logs, comments by issue, attachments by id.
        self.run_records = {}
        self.logs = {}
        self.comments = {}
        self.attachments = {}
        self.resolves = []
        self.refuse_resolve = None

    def issue(self, n, status="blocked", by_user=False, **extra):
        self.issues[uid(n)] = {"id": uid(n), "identifier": f"LAB-{n}", "title": f"Issue {n}", "status": status,
                               "issueNumber": n, "assigneeAgentId": RESEARCHER,
                               "createdByUserId": JUSTIN if by_user else None, **extra}
        return uid(n)

    def fetch(self, path, limit):
        self.calls.append(("GET", path, None))
        if not bb.allowed("GET", path):
            raise AssertionError(f"the bridge fetched {path}, which isn't in ROUTES")
        data, kind = self.attachments[path.split("/")[3]]
        return data, kind

    def ask(self, n, issue, kind, payload, **extra):
        self.interactions[uid(n)] = {"id": uid(n), "issueId": issue, "kind": kind, "status": "pending",
                                     "createdAt": f"2026-11-05T00:00:{n % 60:02d}Z", "createdByAgentId": RESEARCHER,
                                     "payload": payload, "result": None, **extra}
        return uid(n)

    def call(self, method, path, body=None):
        self.calls.append((method, path, copy.deepcopy(body)))
        if not bb.allowed(method, path):
            raise AssertionError(f"the bridge called {method} {path}, which isn't in ROUTES")
        if self.down:
            raise bb.Failure(f"{method} {path.split('?')[0]}: can't reach Paperclip: refused")
        route, _, query = path.partition("?")
        parts = route.strip("/").split("/")
        if route == "/api/companies":
            return [{"id": uid(99), "issuePrefix": "OTHER"}, {"id": COMPANY, "issuePrefix": "LAB"}]
        if route == f"/api/companies/{COMPANY}/agents":
            return [{"id": RESEARCHER, "name": "Researcher"}, {"id": REVIEWER, "name": "Reviewer"}, {"id": CODEX, "name": "Codex"},
                    {"id": DESIGNER, "name": "Designer"}, {"id": COORDINATOR, "name": "Coordinator"}]
        if route == f"/api/companies/{COMPANY}/heartbeat-runs":
            return list(self.runs)
        if parts[:2] == ["api", "agents"] and parts[3:] == ["wakeup"]:
            self.wakes.append((parts[2], body))
            return self.wake_answers.pop(0) if self.wake_answers else {"id": "w", "status": "queued"}
        if route == f"/api/companies/{COMPANY}/issues":
            statuses = dict(p.split("=") for p in query.split("&"))["status"].split(",")
            # As Paperclip's list does: no execution state, hold or work products,
            # which only the issue itself has.
            return [{**{k: v for k, v in i.items() if k not in ("executionBlocker", "workProducts")}, "executionState": None}
                    for i in self.issues.values() if i["status"] in statuses]
        if parts[:2] == ["api", "issues"] and len(parts) == 3:
            if parts[2] not in self.issues:
                raise bb.Failure(f"GET {route}: HTTP 404 Issue not found")
            # As Paperclip's issue does: no run going, which only the list has.
            return {k: copy.deepcopy(v) for k, v in self.issues[parts[2]].items() if k != "activeRun"}
        if parts[:2] == ["api", "heartbeat-runs"]:
            if len(parts) == 4:
                return {"runId": parts[2], "store": "local_file", "content": self.logs.get(parts[2], "")}
            return copy.deepcopy(self.run_records[parts[2]])
        if parts[:2] == ["api", "issues"] and parts[3] == "comments":
            assert query == "order=desc&limit=100", query
            return list(self.comments.get(parts[2], []))
        if parts[:2] == ["api", "issues"] and parts[3:] == ["recovery-actions", "resolve"]:
            self.resolves.append((parts[2], copy.deepcopy(body)))
            if self.refuse_resolve:
                raise bb.Failure(f"POST {route}: HTTP 409 {self.refuse_resolve}")
            issue = self.issues[parts[2]]
            # As Paperclip does: the active action, or with none active, the
            # settled one the hold names, which the board may reopen.
            assert body["actionId"] == ((issue.get("activeRecoveryAction") or {}).get("id")
                                        or (issue.get("executionBlocker") or {}).get("recoveryActionId")), body
            issue.update(status=body["sourceIssueStatus"], executionBlocker=None, activeRecoveryAction=None)
            return {"ok": True}
        if route == f"/api/companies/{COMPANY}/approvals":
            assert query == "status=pending", query
            return [a for a in self.approvals.values() if a["status"] == "pending"]
        if parts[:2] == ["api", "approvals"]:
            approval = self.approvals.get(parts[2])
            if approval is None:
                raise bb.Failure(f"GET /api/approvals/{parts[2]}: HTTP 404 Approval not found")
            if len(parts) == 3:
                return approval
            if approval["status"] != "pending":
                raise bb.Failure(f"POST {route}: HTTP 422 Only pending approvals can be decided")
            approval.update(status="approved" if parts[3] == "approve" else "rejected",
                            decisionNote=(body or {}).get("decisionNote"))
            return approval
        if parts[:2] == ["api", "issues"] and parts[3] == "interactions":
            if len(parts) == 4:
                return [i for i in self.interactions.values() if i["issueId"] == parts[2]]
            interaction = self.interactions[parts[4]]
            if interaction["status"] != "pending":
                raise bb.Failure(f"POST {route}: HTTP 409 Interaction is not pending")
            action = parts[5]
            if action == "respond":
                interaction.update(status="answered", result={"version": 1, "answers": body["answers"]})
            elif action == "accept":
                interaction.update(status="accepted", result={"version": 1, "outcome": "accepted", **body})
            else:
                interaction.update(status="rejected", result={"version": 1, "outcome": "rejected", "reason": body.get("reason")})
            return interaction
        raise AssertionError(f"the fake has no {method} {path}")


class FakeChannel:
    def __init__(self, name):
        self.name = name
        self.sent, self.edits, self.albums = [], [], []
        # What went out, in order, as ("album", n) and ("send", token).
        self.order = []
        self.down = None
        self.edit_error = None

    async def send(self, card):
        self.sent.append(card)
        self.order.append(("send", card["token"]))
        return [1, len(self.sent)]

    async def send_album(self, images):
        self.albums.append(images)
        self.order.append(("album", len(images)))
        return [[1, 1000 + len(self.albums)]]

    async def edit(self, ref, card):
        if self.edit_error:
            raise bb.Failure(f"editMessageText: {self.edit_error}")
        self.edits.append((ref, card))

    def trouble(self):
        return self.down


def question(prompt="Which tree?", mode="single", options=("pine (recommended)", "oak"), **extra):
    return {"version": 1, "title": prompt, "questions": [{
        "id": "q1", "prompt": prompt, "selectionMode": mode,
        "options": [{"id": f"o{n}", "label": label, "description": f"trade-off {n}"} for n, label in enumerate(options)],
        **extra}]}


def run(coro):
    return asyncio.run(coro)


def latest(channel, token):
    edits = [card for _, card in channel.edits if card["token"] == token]
    return edits[-1] if edits else None


def actions(card):
    return [action for row in card["rows"] for _, action in row]


async def core_tests(tmp):
    pc = FakePaperclip()
    a, b = pc.issue(5), pc.issue(6, status="in_progress")
    single = pc.ask(1, a, "ask_user_questions", question())
    multi = pc.ask(2, b, "ask_user_questions", question("Which ones?", "multi", ("red", "green", "blue"), allowOther=True))
    confirm = pc.ask(3, b, "request_confirmation", {"version": 1, "prompt": "Restart the gateway?", "detailsMarkdown": "**bold** stays plain"})
    form = pc.ask(4, b, "ask_user_questions", {"version": 1, "questions": [question()["questions"][0], {**question()["questions"][0], "id": "q2"}]})
    checkbox = pc.ask(5, b, "request_checkbox_confirmation", {
        "version": 1, "prompt": "Which hosts?", "options": [{"id": "h1", "label": "agents"}, {"id": "h2", "label": "workbench"}],
        "defaultSelectedOptionIds": ["h1"], "minSelected": 1, "maxSelected": 1})
    agent_only = pc.ask(6, b, "ask_user_questions", question("For the coordinator"), addresseeAgentId=uid(77))
    done_one = pc.ask(7, b, "ask_user_questions", question())
    pc.interactions[done_one]["status"] = "answered"
    tool = pc.ask(8, b, "request_confirmation", {"version": 1, "prompt": "Run a tool?", "toolAction": {"toolName": "x"}})
    pc.approvals[uid(50)] = {"id": uid(50), "type": "request_board_approval", "status": "pending", "createdAt": "2026-11-05T00:01:00Z",
                             "requestedByAgentId": RESEARCHER,
                             "payload": {"title": "Open port 443", "summary": "For the dashboard", "risks": ["exposure"]}}

    tg, sc = FakeChannel("Telegram"), FakeChannel("Second")
    bridge = bb.Bridge(pc, tmp, "https://paperclip.example/LAB")
    bridge.channels = [tg, sc]
    await bridge.pass_once()
    keys = {f"i:{single}", f"i:{multi}", f"i:{confirm}", f"i:{form}", f"i:{checkbox}", f"i:{tool}", f"a:{uid(50)}"}
    check("the first pass sends every pending item for the board to both channels, oldest first",
          len(tg.sent) == len(keys) == len(sc.sent) and tg.sent[0]["token"] == bb.token_of(f"i:{single}")
          and set(bridge.state["items"]) == keys)
    check("an interaction addressed to an agent and an answered one aren't sent",
          f"i:{agent_only}" not in bridge.state["items"] and f"i:{done_one}" not in bridge.state["items"])
    await bridge.pass_once()
    check("the next pass sends nothing again", len(tg.sent) == len(keys) and len(sc.sent) == len(keys))

    status = json.loads((pathlib.Path(tmp) / "status.json").read_text())
    check("status.json says the pass worked and where each waiting item went",
          status.get("last_ok") and not status.get("last_error")
          and all(w["sent"] == ["Second", "Telegram"] for w in status["waiting"]) and len(status["waiting"]) == len(keys))
    check("status.json says when each was asked and when it reached each channel",
          all(w["created"] and sorted(w["sent_at"]) == ["Second", "Telegram"]
              and all(bb.iso(bb.now())[:10] in at for at in w["sent_at"].values()) for w in status["waiting"]))

    cards = {card["token"]: card for card in tg.sent}
    card = cards[bb.token_of(f"i:{single}")]
    check("a single-choice question has the issue, the agent, the options and their trade-offs, and a button each",
          card["text"].startswith("LAB-5 · Researcher asks") and "1. pine (recommended): trade-off 0" in card["text"]
          and actions(card) == ["o0", "o1"] and card["url"] == "https://paperclip.example/LAB/issues/LAB-5")
    check("Markdown in a confirmation stays plain text",
          "**bold** stays plain" in cards[bb.token_of(f"i:{confirm}")]["text"]
          and actions(cards[bb.token_of(f"i:{confirm}")]) == ["ok", "no", "xno"])
    check("a card of two questions with the same option ids gets a row each and Submit; a tool action gets the link alone",
          actions(cards[bb.token_of(f"i:{form}")]) == ["q0o0", "q0o1", "q1o0", "q1o1", "s"]
          and actions(cards[bb.token_of(f"i:{tool}")]) == [] and "Answer this one in Paperclip." in cards[bb.token_of(f"i:{tool}")]["text"])
    approval = cards[bb.token_of(f"a:{uid(50)}")]
    check("an approval shows its type, title, summary and risks, links to itself, and approves in one tap",
          "Board approval" in approval["text"] and "Open port 443" in approval["text"] and "- exposure" in approval["text"]
          and approval["url"] == f"https://paperclip.example/LAB/approvals/{uid(50)}" and actions(approval)[:2] == ["ok", "no"])
    check("a checkbox confirmation starts with its defaults ticked",
          cards[bb.token_of(f"i:{checkbox}")]["rows"][0][0][0].startswith("☑"))

    # Answering.
    ok, notice = await bridge.press("Telegram", bb.token_of(f"i:{single}"), "o1")
    check("picking an option answers the question with it in Paperclip",
          ok and pc.interactions[single]["result"]["answers"] == [{"questionId": "q1", "optionIds": ["o1"]}] and notice == "Sent: oak")
    done = latest(sc, bb.token_of(f"i:{single}"))
    check("every copy says where and what, and loses its buttons",
          done and done["status"] == "✓ Answered in Telegram: oak" and done["rows"] == []
          and latest(tg, bb.token_of(f"i:{single}"))["status"] == done["status"])
    ok, notice = await bridge.press("Second", bb.token_of(f"i:{single}"), "o0")
    check("a second press on an answered item does nothing", not ok and notice == "Already answered."
          and pc.interactions[single]["result"]["answers"][0]["optionIds"] == ["o1"])

    token = bb.token_of(f"i:{multi}")
    ok, notice = await bridge.press("Second", token, "s")
    check("submitting a multiple choice with nothing picked asks for a pick", not ok and "at least one" in notice)
    await bridge.press("Second", token, "t0")
    await bridge.press("Telegram", token, "t2")
    card = latest(tg, token)
    check("toggles show on every copy", card["rows"][0][0][0].startswith("☑") and card["rows"][2][0][0].startswith("☑")
          and latest(sc, token)["rows"][1][0][0].startswith("☐"))
    await bridge.press("Second", token, "t2")
    ok, _ = await bridge.press("Second", token, "xa", "teal")
    check("Other sends what's picked and the text",
          ok and pc.interactions[multi]["result"]["answers"] == [{"questionId": "q1", "optionIds": ["o0"], "otherText": "teal"}]
          and latest(tg, token)["status"] == "✓ Answered in Second: red, teal")

    token = bb.token_of(f"i:{checkbox}")
    await bridge.press("Telegram", token, "t1")
    ok, notice = await bridge.press("Telegram", token, "ok")
    check("a checkbox confirmation keeps to its limits", not ok and notice == "Pick at most 1.")
    await bridge.press("Telegram", token, "t0")
    ok, _ = await bridge.press("Telegram", token, "ok")
    check("accepting a checkbox confirmation sends what's ticked",
          ok and pc.interactions[checkbox]["status"] == "accepted" and pc.interactions[checkbox]["result"]["selectedOptionIds"] == ["h2"])

    ok, notice = await bridge.press("Telegram", bb.token_of(f"i:{confirm}"), "xno", "  ")
    check("a reason that's blank doesn't go", not ok and pc.interactions[confirm]["status"] == "pending")
    ok, _ = await bridge.press("Telegram", bb.token_of(f"i:{confirm}"), "xno", "not now")
    check("rejecting with a reason sends it", ok and pc.interactions[confirm]["result"]["reason"] == "not now")

    ok, _ = await bridge.press("Second", bb.token_of(f"a:{uid(50)}"), "ok")
    check("an approval approves in one tap", ok and pc.approvals[uid(50)]["status"] == "approved")
    ok, notice = await bridge.press("Second", bb.token_of(f"i:{tool}"), "ok")
    check("a press can't answer what only Paperclip can", not ok and pc.interactions[tool]["status"] == "pending")
    ok, notice = await bridge.press("Second", "deadbeef", "ok")
    check("a press for something unknown is refused", not ok)

    # Answered elsewhere, cancelled, and gone.
    pc.interactions[form].update(status="answered", result={"version": 1, "answers": [
        {"questionId": "q1", "optionIds": ["o0"]}, {"questionId": "q2", "optionIds": [], "otherText": "maple"}]})
    pc.interactions[tool].update(status="cancelled")
    answered = dict(status["answered"])
    before = len(tg.edits)
    await bridge.pass_once()
    check("an answer given in Paperclip shows on every copy and counts as Paperclip's",
          latest(tg, bb.token_of(f"i:{form}"))["status"] == "✓ Answered in Paperclip: 1. pine (recommended); 2. maple"
          and latest(sc, bb.token_of(f"i:{form}")) is not None)
    check("a cancelled one says it's no longer waiting",
          latest(tg, bb.token_of(f"i:{tool}"))["status"] == "No longer waiting: cancelled.")
    check("what the bridge answered itself isn't edited again", len(tg.edits) == before + 2)
    status = json.loads((pathlib.Path(tmp) / "status.json").read_text())
    check("status.json counts answers by channel and keeps what finished",
          status["answered"] == {"Telegram": 3, "Second": 2, "Paperclip": 1} and answered == {}
          and status["waiting"] == [] and {r["via"] for r in status["recent"]} == {"Telegram", "Second", "Paperclip", None})
    check("nothing is left in state.json", json.loads((pathlib.Path(tmp) / "state.json").read_text())["items"] == {})

    # A failed read finishes nothing; a restart doesn't resend.
    late = pc.ask(9, a, "request_confirmation", {"version": 1, "prompt": "Late?"})
    await bridge.pass_once()
    pc.down = True
    await bridge.pass_once()
    status = json.loads((pathlib.Path(tmp) / "status.json").read_text())
    check("a pass that can't read Paperclip says so and keeps what's waiting",
          "can't reach Paperclip" in status["last_error"] and f"i:{late}" in bridge.state["items"])
    pc.down = False
    again = bb.Bridge(pc, tmp, "https://paperclip.example/LAB")
    tg2, sc2 = FakeChannel("Telegram"), FakeChannel("Second")
    again.channels = [tg2, sc2]
    await again.pass_once()
    check("after a restart, nothing already sent goes again", tg2.sent == [] and sc2.sent == [])
    sc2.down = "not connected"
    pc.ask(10, a, "request_confirmation", {"version": 1, "prompt": "While one is down?"})
    await again.pass_once()
    status = json.loads((pathlib.Path(tmp) / "status.json").read_text())
    check("a channel that's down is skipped and named, and gets the item once it's back",
          len(tg2.sent) == 1 and sc2.sent == [] and "Second: not connected" in status["last_error"])
    sc2.down = None
    await again.pass_once()
    check("…and then it goes", len(sc2.sent) == 1)

    check("every call the bridge made is in ROUTES", all(bb.allowed(m, p) for m, p, _ in pc.calls))
    for method, path in [("POST", f"/api/issues/{a}/comments"), ("PATCH", f"/api/issues/{a}"), ("POST", "/api/board-api-keys"),
                         ("DELETE", f"/api/approvals/{uid(50)}"), ("POST", f"/api/issues/{a}/interactions/{single}/cancel"),
                         ("GET", "/api/companies/x/agents"), ("POST", f"/api/approvals/{uid(50)}/approve/../../x")]:
        check(f"ROUTES refuses {method} {path}", not bb.allowed(method, path))


def q(qid, prompt, mode, labels, why="why", **extra):
    return {"id": qid, "prompt": prompt, "selectionMode": mode,
            "options": [{"id": f"o{n}", "label": label, "description": f"{why} {n}"} for n, label in enumerate(labels)], **extra}


def form_payload(why="why"):
    name = q("name", "Host name?", "single", ["home-assistant (recommended)", "hass"], why)
    name["options"].append({"id": "o2", "label": "Something else", "freeText": True})
    return {"version": 1, "title": "Home Assistant requirements", "questions": [
        q("radios", "USB sticks or network coordinators?", "single", ["USB sticks (recommended)", "Network coordinators"], why),
        q("homekit", "HomeKit Bridge?", "single", ["Yes (recommended)", "No"], why, allowOther=True),
        q("addons", "Add-ons or custom integrations?", "multi", ["Neither (recommended)", "Add-ons", "Custom integrations"], why),
        name]}


async def form_tests(tmp):
    """A card of several questions: a row of buttons each, picks marked on
    every copy, and one Submit that answers them all."""
    pc = FakePaperclip()
    a = pc.issue(7)
    four = pc.ask(1, a, "ask_user_questions", form_payload())
    five = pc.ask(2, a, "ask_user_questions", {"version": 1, "questions": [q(f"q{n}", f"Question {n}?", "single", ["a", "b"]) for n in range(5)]})
    crowded = pc.ask(3, a, "ask_user_questions", {"version": 1, "questions": [
        q("x", "X?", "single", ["a", "b", "c", "d", "e"], allowOther=True), q("y", "Y?", "single", ["a", "b"])]})
    optional = pc.ask(4, a, "ask_user_questions", {"version": 1, "questions": [
        q("must", "Must?", "single", ["a", "b"]), q("maybe", "Maybe?", "multi", ["c", "d"], required=False)]})
    tg, sc = FakeChannel("Telegram"), FakeChannel("Second")
    bridge = bb.Bridge(pc, tmp, "https://paperclip.example/LAB")
    bridge.channels = [tg, sc]
    await bridge.pass_once()
    cards = {card["token"]: card for card in tg.sent}
    token = bb.token_of(f"i:{four}")
    card = cards[token]
    check("a card of four questions gets a row of buttons each and Submit, five rows in all",
          [[action for _, action in row] for row in card["rows"]]
          == [["q0o0", "q0o1"], ["q1o0", "q1o1", "xq1"], ["q2o0", "q2o1", "q2o2"], ["q3o0", "q3o1", "xq3o2"], ["s"]])
    check("its text numbers each question and option, and says nothing goes until Submit",
          "1) USB sticks or network coordinators?" in card["text"] and "1.1 USB sticks (recommended): why 0" in card["text"]
          and "3.3 Custom integrations: why 2" in card["text"] and "(Pick any.)" in card["text"] and "(Pick one.)" in card["text"]
          and "2. Other: your own answer" in card["text"] and "Nothing is sent until then." in card["text"]
          and card["url"] == "https://paperclip.example/LAB/issues/LAB-7")
    check("its buttons say which question and option, and start with nothing marked",
          card["rows"][0][0][0] == "○ 1.1 USB sticks (recommended)" and card["rows"][2][0][0] == "☐ 3.1 Neither (recommended)"
          and card["rows"][3][2][0] == "○ 4.3 Something else…" and card["status"] is None)
    check("five questions, or a question with more buttons than a row holds, get the link alone",
          actions(cards[bb.token_of(f"i:{five}")]) == [] and "…and 2 more questions." in cards[bb.token_of(f"i:{five}")]["text"]
          and "Answer this one in Paperclip." in cards[bb.token_of(f"i:{five}")]["text"]
          and actions(cards[bb.token_of(f"i:{crowded}")]) == [])

    ok, notice = await bridge.press("Telegram", token, "s")
    check("Submit with nothing picked names the question that needs an answer",
          not ok and notice == "Answer question 1 first." and pc.interactions[four]["status"] == "pending")
    await bridge.press("Telegram", token, "q0o0")
    await bridge.press("Second", token, "q0o1")
    check("a pick-one question keeps the latest pick, shown on every copy, and nothing goes to Paperclip",
          latest(tg, token)["rows"][0][0][0].startswith("○") and latest(tg, token)["rows"][0][1][0].startswith("●")
          and latest(sc, token)["rows"][0][1][0].startswith("●") and not [c for c in pc.calls if c[0] == "POST"])
    for action in ("q2o1", "q2o2", "q2o1"):
        await bridge.press("Second", token, action)
    check("a pick-any question toggles",
          [label[0] for label, _ in latest(tg, token)["rows"][2]] == ["☐", "☐", "☑"])
    ok, notice = await bridge.press("Telegram", token, "xq1", "Only for the lights")
    check("Other keeps its text for Submit, and the card shows what's picked so far",
          ok and notice == "Kept. Submit sends every answer." and latest(tg, token)["rows"][1][2][0] == "✎ 2. Other…"
          and latest(tg, token)["status"] == "So far: 1. Network coordinators; 2. Only for the lights; 3. Custom integrations")
    ok, _ = await bridge.press("Telegram", token, "xq3o2", "  ")
    check("a free-text option needs text", not ok)
    await bridge.press("Telegram", token, "xq3o2", "ha-new")
    check("a free-text option is picked with its text", latest(tg, token)["status"].endswith("4. Something else, ha-new"))
    await bridge.press("Telegram", token, "q3o0")
    check("picking another option drops the free-text option's text",
          latest(tg, token)["status"].endswith("4. home-assistant (recommended)") and "ha-new" not in latest(tg, token)["status"])
    results = [await bridge.press("Telegram", token, action) for action in ("q9o0", "q0o9", "xq0", "o0")]
    check("a press for a question or option that isn't there, Other where it isn't offered, or a one-question action, is refused",
          not any(ok for ok, _ in results))
    item = bridge.state["items"][f"i:{four}"]["item"]
    check("text prompts name the question, or the free-text option",
          bb.text_prompt(item, "xq1") == ("LAB-7: question 2", "HomeKit Bridge?")
          and bb.text_prompt(item, "xq3o2") == ("LAB-7: question 4", "Something else"))
    ok, notice = await bridge.press("Second", token, "s")
    check("Submit sends every answer in one call, each to its own question",
          ok and pc.interactions[four]["result"]["answers"] == [
              {"questionId": "radios", "optionIds": ["o1"]},
              {"questionId": "homekit", "optionIds": [], "otherText": "Only for the lights"},
              {"questionId": "addons", "optionIds": ["o2"]},
              {"questionId": "name", "optionIds": ["o0"]}]
          and len([c for c in pc.calls if c[0] == "POST"]) == 1)
    check("every copy says what was sent, and loses its buttons",
          latest(sc, token)["status"] == "✓ Answered in Second: 1. Network coordinators; 2. Only for the lights; "
                                         "3. Custom integrations; 4. home-assistant (recommended)"
          and latest(sc, token)["rows"] == [])

    token = bb.token_of(f"i:{optional}")
    await bridge.press("Telegram", token, "q0o1")
    again = bb.Bridge(pc, tmp, "https://paperclip.example/LAB")
    again.channels = [FakeChannel("Telegram"), FakeChannel("Second")]
    check("picks survive a restart", again.card(again.state["items"][f"i:{optional}"])["rows"][0][1][0].startswith("●"))
    ok, _ = await again.press("Telegram", token, "s")
    check("a question that isn't required can be left out",
          ok and pc.interactions[optional]["result"]["answers"] == [{"questionId": "must", "optionIds": ["o1"]}])

    # Long trade-offs: Telegram's limit takes them, and a smaller one, 1,900 here, gets every question without them.
    entry = {"token": "abcdef12", "item": {**item, "payload": form_payload("x" * 380)}}
    card = bb.render(entry, "https://paperclip.example/LAB")
    long, short = bb.card_text(card, bb.Telegram.LIMIT), bb.card_text(card, 1900)
    check("a card too long for its channel drops the descriptions but keeps every question and option",
          len(short) <= 1900 and "x" * 300 not in short and "4) Host name?" in short and "4.3 Something else" in short
          and "Nothing is sent until then." in short and "x" * 300 in long and len(long) <= bb.Telegram.LIMIT)


class FakeTelegramApi:
    def __init__(self):
        self.calls = []
        self.uploads = []
        self.next_id = 100
        # Refuse photos, as Telegram does one too tall for a photo.
        self.refuse_photos = False

    def message(self, params):
        self.next_id += 1
        return {"message_id": self.next_id, "chat": {"id": params["chat_id"], "type": "private"}}

    def __call__(self, method, params, timeout=30, files=None):
        self.calls.append((method, copy.deepcopy(params)))
        if files is not None:
            self.uploads.append((method, copy.deepcopy(params), files))
        photos = method == "sendPhoto" or any(m["type"] == "photo" for m in params.get("media") or [])
        if self.refuse_photos and photos:
            raise bb.Failure(f"{method}: Bad Request: PHOTO_INVALID_DIMENSIONS")
        if method == "sendMediaGroup":
            return [self.message(params) for _ in params["media"]]
        if method in ("sendMessage", "sendPhoto", "sendVideo", "sendDocument"):
            return self.message(params)
        return True

    def called(self, method):
        return [p for m, p in self.calls if m == method]


async def telegram_tests(tmp):
    pc = FakePaperclip()
    a = pc.issue(5)
    confirm = pc.ask(1, a, "request_confirmation", {"version": 1, "prompt": "Restart?"})
    api = FakeTelegramApi()
    bridge = bb.Bridge(pc, tmp, "https://paperclip.example/LAB")
    tg = bb.Telegram(api, str(JUSTIN_TG), bridge)
    bridge.channels = [tg]
    await bridge.pass_once()
    sent = api.called("sendMessage")[0]
    buttons = [b for row in sent["reply_markup"]["inline_keyboard"] for b in row]
    check("Telegram gets a DM to Justin, as plain text, with buttons and the link",
          sent["chat_id"] == JUSTIN_TG and "parse_mode" not in sent and buttons[-1] == {
              "text": "Open in Paperclip", "url": "https://paperclip.example/LAB/issues/LAB-5"}
          and all(len(b["callback_data"].encode()) <= 64 for b in buttons if "callback_data" in b))
    token = bb.token_of(f"i:{confirm}")

    def press(sender, data, chat="private"):
        return {"update_id": 1, "callback_query": {"id": "cq", "from": {"id": sender}, "data": data,
                                                   "message": {"message_id": 101, "chat": {"id": sender, "type": chat}}}}

    await tg.handle(press(999, f"{token}:ok"))
    await tg.handle(press(JUSTIN_TG, f"{token}:ok", chat="group"))
    check("a press from anyone else, or from Justin outside a DM, does nothing",
          pc.interactions[confirm]["status"] == "pending" and not api.called("answerCallbackQuery"))
    await tg.handle({"update_id": 2, "message": {"message_id": 5, "from": {"id": 999}, "chat": {"id": 999, "type": "private"}, "text": "hi"}})
    check("a message from anyone else gets no answer", len(api.called("sendMessage")) == 1)

    await tg.handle(press(JUSTIN_TG, f"{token}:xno"))
    prompt = api.called("sendMessage")[-1]
    check("a press that needs text asks for a reply", prompt["reply_markup"] == {"force_reply": True} and "reject" in prompt["text"])
    prompt_id = api.next_id
    await tg.handle({"update_id": 3, "message": {"message_id": 6, "from": {"id": JUSTIN_TG}, "chat": {"id": JUSTIN_TG, "type": "private"},
                                                 "text": "too risky", "reply_to_message": {"message_id": prompt_id}}})
    check("the reply rejects with that reason and the copy is edited",
          pc.interactions[confirm]["result"]["reason"] == "too risky"
          and api.called("editMessageText")[-1]["text"].endswith("✓ Answered in Telegram: Rejected: too risky")
          and api.called("editMessageText")[-1]["reply_markup"]["inline_keyboard"] == [[{"text": "Open in Paperclip", "url": "https://paperclip.example/LAB/issues/LAB-5"}]])

    second = pc.ask(2, a, "ask_user_questions", question())
    await bridge.pass_once()
    await tg.handle(press(JUSTIN_TG, f"{bb.token_of(f'i:{second}')}:o0"))
    check("a tap answers and Telegram says what was sent",
          pc.interactions[second]["status"] == "answered" and api.called("answerCallbackQuery")[-1]["text"] == "Sent: pine (recommended)")

    form = pc.ask(3, a, "ask_user_questions", form_payload())
    await bridge.pass_once()
    token = bb.token_of(f"i:{form}")
    await tg.handle(press(JUSTIN_TG, f"{token}:xq1"))
    prompt = api.called("sendMessage")[-1]
    check("a form's Other asks for a reply naming its question",
          prompt["reply_markup"] == {"force_reply": True} and prompt["text"].startswith("LAB-5: question 2. HomeKit Bridge?"))
    await tg.handle({"update_id": 4, "message": {"message_id": 7, "from": {"id": JUSTIN_TG}, "chat": {"id": JUSTIN_TG, "type": "private"},
                                                 "text": "lights only", "reply_to_message": {"message_id": api.next_id}}})
    check("the reply is kept for Submit, not sent, and Telegram says so",
          pc.interactions[form]["status"] == "pending" and api.called("sendMessage")[-1]["text"] == "Kept. Submit sends every answer."
          and bridge.state["items"][f"i:{form}"]["texts"] == {"homekit": "lights only"})

    # The real API client against a fake Telegram: errors never carry the token.
    secret = "123456:" + "Zz" * 17

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            body = json.dumps({"ok": False, "error_code": 401, "description": f"Unauthorized for {self.path}"}).encode()
            self.send_response(401)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        bb.TelegramApi(secret, f"http://127.0.0.1:{server.server_port}")("getMe", {})
        check("a refused Telegram call raises", False)
    except bb.Failure as err:
        check("a refused Telegram call doesn't carry the token", secret not in str(err) and "Unauthorized" in str(err))
    try:
        bb.TelegramApi(secret, "http://127.0.0.1:1")("getMe", {})
    except bb.Failure as err:
        check("an unreachable Telegram doesn't carry the token", secret not in str(err))
    server.shutdown()


def hold(pc, n, cause=bb.RECONCILE, owner="board", source="automation", seconds=1, log="", comment=False, **extra):
    """An issue Paperclip holds after it stopped a run of its own: LAB-224's
    case, a run of the Coordinator's cancelled after a second."""
    run, action = uid(1000 + n), uid(2000 + n)
    issue = pc.issue(n, assigneeAgentId=COORDINATOR,
                     activeRecoveryAction={"id": action, "ownerType": owner, "status": "active", "cause": cause},
                     executionBlocker={"recoveryActionId": action, "runId": run, "agentId": COORDINATOR, "cause": cause,
                                       "runStatus": "cancelled"}, **extra)
    began = datetime.datetime(2026, 12, 14, 0, 54, 50, tzinfo=datetime.timezone.utc)
    pc.run_records[run] = {"id": run, "issueId": issue, "agentId": COORDINATOR, "invocationSource": source,
                           "status": "cancelled", "errorCode": "legacy_disposition_repair_suppressed",
                           "createdAt": bb.iso(began), "startedAt": bb.iso(began),
                           "finishedAt": bb.iso(began + datetime.timedelta(seconds=seconds)),
                           "lastOutputBytes": len(log) or None}
    pc.logs[run] = log
    if comment:
        pc.comments[issue] = [{"id": "c1", "createdByRunId": run, "body": "Starting on it"}]
    return issue, run, action


def review_hold(pc, n, error=bb.HANDED_ON, agent=REVIEWER, writer_ran=True):
    """LAB-244's: the Reviewer asked for changes, Paperclip stopped its run as
    that handed the issue to Codex, and when Codex sent it back Paperclip held
    the review on that run."""
    run, action = uid(1000 + n), uid(2000 + n)
    issue = pc.issue(n, status="in_review", by_user=True, assigneeAgentId=REVIEWER, statusVersion=15,
                     executionState={"status": "pending", "currentStageId": f"s{n}", "currentStageType": "review",
                                     "currentParticipant": {"type": "agent", "agentId": REVIEWER, "userId": None},
                                     "returnAssignee": {"type": "agent", "agentId": CODEX, "userId": None}},
                     activeRecoveryAction={"id": action, "ownerType": "board", "status": "active", "cause": bb.RECONCILE},
                     executionBlocker={"recoveryActionId": action, "runId": run, "agentId": agent, "cause": bb.RECONCILE,
                                       "runStatus": "cancelled"})
    pc.run_records[run] = {"id": run, "issueId": issue, "agentId": agent, "invocationSource": "assignment",
                           "status": "cancelled", "errorCode": error, "createdAt": "2026-12-14T19:39:08Z",
                           "startedAt": "2026-12-14T19:39:08Z", "finishedAt": "2026-12-14T19:43:44Z",
                           "lastOutputBytes": 73869}
    pc.logs[run] = '{"chunk":"[hermes-gateway] creating run\\n"}\n'
    if writer_ran:
        pc.runs.append({"id": f"w{n}", "agentId": CODEX, "issueId": issue, "createdAt": "2026-12-14T19:43:46Z"})
    return issue, run, action


def rehold(pc, issue, run, n):
    """Paperclip holding the review again, as it does a second after any clear
    the reviewer's wake doesn't beat."""
    action = uid(3000 + n)
    pc.issues[issue].update(activeRecoveryAction={"id": action, "ownerType": "board", "status": "active",
                                                  "cause": bb.RECONCILE},
                            executionBlocker={"recoveryActionId": action, "runId": run, "agentId": REVIEWER,
                                              "cause": bb.RECONCILE, "runStatus": "cancelled"})


def folder(tmp, name):
    path = pathlib.Path(tmp) / name
    path.mkdir()
    return path


def texts(channel, token):
    """Every text a status message has shown, in order."""
    return [c["text"] for c in channel.sent if c["token"] == token] + [c["text"] for _, c in channel.edits if c["token"] == token]


def pings(channel):
    return [c["text"] for c in channel.sent if not c.get("quiet") and c["token"].startswith(tuple("0123456789abcdef"))
            and ("is held" in c["text"] or "ready to land" in c["text"])]


async def review_hold_tests(tmp):
    pc = FakePaperclip()
    held, run, action = review_hold(pc, 80)
    review_hold(pc, 81, error="process_lost")
    review_hold(pc, 82, writer_ran=False)
    review_hold(pc, 83, agent=DESIGNER)
    tg = FakeChannel("Telegram")
    bridge = bb.Bridge(pc, tmp, "https://paperclip.example/LAB", hold_grace=0)
    bridge.channels = [tg]
    await bridge.pass_once()
    body = pc.resolves[0][1] if len(pc.resolves) == 1 else {}
    check("a hold on the reviewer's run, stopped as it handed the issue on, is resolved as restored, left in review",
          [i for i, _ in pc.resolves] == [held] and body == {
              "actionId": action, "outcome": "restored", "sourceIssueStatus": "in_review",
              "resolutionNote": f"Cleared by board-bridge: Paperclip stopped Reviewer's run {run} as its verdict handed "
                                "LAB-80 to Codex, who has run since, so this is a new round. Waking Reviewer for it."})
    calls = [(m, p.split("?")[0]) for m, p, _ in pc.calls]
    at = calls.index(("POST", f"/api/issues/{held}/recovery-actions/resolve"))
    check("  ...and the reviewer is woken for the review straight after, before Paperclip can hold it again",
          calls[at + 1] == ("POST", f"/api/agents/{REVIEWER}/wakeup")
          and pc.wakes == [(REVIEWER, {"source": "assignment", "triggerDetail": "system",
                                       "reason": "execution_review_requested",
                                       "payload": {"issueId": held, "mutation": "update"}})])
    why = {pc.issues[i]["identifier"]: (v["verdict"], v["why"]) for i, v in bridge.verdicts.items()}
    check("  ...but not when the run ended some other way, the writer hasn't run since, or the run isn't the reviewer's",
          why["LAB-81"] == ("needs", "the reviewer's run it stopped ended process_lost, not as it handed the issue on")
          and why["LAB-82"] == ("needs", "the writer hasn't run on it since the reviewer's run it stopped")
          and why["LAB-83"] == ("needs", "a review stage waits on it, and the run it stopped isn't the reviewer's"))
    check("  ...and its status message says board-bridge cleared it",
          "Now: Held by Paperclip after a run it stopped; board-bridge cleared it\nNext: Reviewer carries on"
          in texts(tg, bb.token_of(f"s:{held}"))[-1])
    check("every call clearing a review's hold made is in ROUTES", all(bb.allowed(m, p) for m, p, _ in pc.calls))

    # Paperclip skips the wake and holds the review again each time.
    pc = FakePaperclip()
    held, run, _ = review_hold(pc, 84)
    skipped = {"status": "skipped", "reason": "issue_execution_recovery", "message": "The run stopped before it finished"}
    pc.wake_answers = [skipped] * 4
    bridge = bb.Bridge(pc, folder(tmp, "again"), "https://paperclip.example/LAB", hold_grace=0)
    bridge.channels = [FakeChannel("Telegram")]
    await bridge.pass_once()
    check("a skipped wake is a failed clear, tried again",
          bridge.verdicts[held] == {"verdict": "waiting", "why": "board-bridge tries again", "action": uid(2084)})
    for n in (1, 2, 3):
        rehold(pc, held, run, 840 + n)
        await bridge.pass_once()
    check("  ...and once one run's been cleared three times, under new holds too, it's Justin's",
          len(pc.wakes) == 3 and bridge.verdicts[held]["why"]
          == "Paperclip held it again after board-bridge cleared it 3 times")
    pc.issues[held].update(executionBlocker=None, activeRecoveryAction=None)
    await bridge.pass_once()
    check("  ...and the count is forgotten once no hold names the run", bridge.state["review_clears"] == {})


async def hold_tests(tmp):
    pc = FakePaperclip()
    quick, run, action = hold(pc, 60, by_user=True)
    card = pc.ask(1, quick, "request_confirmation", {"version": 1, "prompt": "Approve the plan?"}, title="Approve the plan")
    hold(pc, 61, log='{"chunk":"[paperclip] starting"}\n{"chunk":"[hermes-gateway] creating run\\n"}\n', by_user=True)
    hold(pc, 62, comment=True)
    hold(pc, 63, source="assignment")
    hold(pc, 64, seconds=45)
    hold(pc, 65, cause="native_workspace_sync_out_unrecoverable")
    hold(pc, 66, owner="agent")
    hold(pc, 68, by_user=True, archivedAt="2026-11-03T17:55:15Z")
    tg = FakeChannel("Telegram")
    bridge = bb.Bridge(pc, tmp, "https://paperclip.example/LAB", hold_grace=0)
    bridge.channels = [tg]
    await bridge.pass_once()
    check("a hold isn't cleared while a card waits on its issue, nor any that isn't the narrow case", pc.resolves == [])
    why = {pc.issues[i]["identifier"]: (v["verdict"], v["why"]) for i, v in bridge.verdicts.items()}
    check("  ...the one with a card waits for the answer", why["LAB-60"] == ("waiting", "the card is answered"))
    check("  ...and an archived issue's hold is left alone, even the narrow case", "LAB-68" not in why)
    check("  ...and the rest are left to Justin, saying why", why["LAB-61"] == ("needs", "the run it stopped wrote a log")
          and why["LAB-62"] == ("needs", "the run it stopped left comments")
          and why["LAB-63"] == ("needs", "the run it stopped was started by assignment, not Paperclip")
          and why["LAB-64"] == ("needs", "the run it stopped went on for 45 s")
          and why["LAB-65"] == ("needs", "Paperclip holds it for native_workspace_sync_out_unrecoverable")
          and why["LAB-66"] == ("needs", "its recovery action isn't one the board can clear"))
    status = texts(tg, bb.token_of(f"s:{quick}"))[-1]
    check("the held issue's status message says the card comes first, then the bridge clears the hold",
          "Now: Waiting on you: Approve the plan" in status
          and "Next: board-bridge clears Paperclip's hold and Researcher carries on once you answer" in status)
    check("a held issue a person filed pings once that it needs Justin, and why",
          pings(tg) == ["LAB-61 is held and needs you: the run it stopped wrote a log."])
    check("  ...and its status message says so too",
          "Now: Held by Paperclip\nNext: needs you: the run it stopped wrote a log" in texts(tg, bb.token_of(f"s:{uid(61)}"))[-1])

    pc.interactions[card]["status"] = "accepted"
    await bridge.pass_once()
    body = pc.resolves[0][1] if len(pc.resolves) == 1 else {}
    evidence = body.get("executionReconciliation", {}).pop("outcomeEvidence", "")
    check("once the card is answered, the hold is resolved as restored, back to todo, the run stopped and nothing done",
          [i for i, _ in pc.resolves] == [quick] and body == {
              "actionId": action, "outcome": "restored", "sourceIssueStatus": "todo",
              "executionReconciliation": {"runId": run, "providerStopped": True, "actionOutcome": "not_performed"},
              "resolutionNote": "Cleared by board-bridge: the run Paperclip stopped did nothing, so the work carries on."})
    check("  ...with the run's facts as evidence",
          evidence == f"board-bridge checked run {run}: Paperclip started it itself (automation), it ran 1.0 s and ended "
                      "cancelled (legacy_disposition_repair_suppressed), its log is empty, and it left no comments on LAB-60. "
                      "It did nothing, so there's nothing to reconcile.")
    status = json.loads((pathlib.Path(tmp) / "status.json").read_text())
    check("status.json records the clear", [(c["issue"], c["run"], c["seconds"]) for c in status["cleared"]] == [("LAB-60", run, 1.0)])
    check("the status message says board-bridge cleared it",
          "board-bridge cleared that at " in texts(tg, bb.token_of(f"s:{quick}"))[-1])
    await bridge.pass_once()
    check("a hold is cleared once, and pings don't repeat",
          len(pc.resolves) == 1 and pings(tg) == ["LAB-61 is held and needs you: the run it stopped wrote a log."])
    check("  ...and once it's gone the message moves on, keeping the note",
          texts(tg, bb.token_of(f"s:{quick}"))[-1].split("\n")[1].startswith("Now: With the Coordinator, since ")
          and "board-bridge cleared that at" in texts(tg, bb.token_of(f"s:{quick}"))[-1])
    check("  ...and the holds that went are forgotten", set(bridge.state["holds"]) == {uid(2000 + n) for n in range(61, 67)})
    check("every call clearing holds made is in ROUTES", all(bb.allowed(m, p) for m, p, _ in pc.calls))

    # LAB-226's: the hold names its recovery action, but Paperclip shows none
    # as active.
    pc = FakePaperclip()
    quiet, run, action = hold(pc, 69)
    pc.issues[quiet]["activeRecoveryAction"] = None
    bridge = bb.Bridge(pc, folder(tmp, "inactive"), "https://paperclip.example/LAB", hold_grace=0)
    bridge.channels = [FakeChannel("Telegram")]
    await bridge.pass_once()
    check("a hold whose recovery action Paperclip doesn't show as active is still cleared, by the hold's own id",
          [(i, b["actionId"]) for i, b in pc.resolves] == [(quiet, action)])

    # LAB-244's: the stopped run's log is one line, Paperclip's own notice.
    pc = FakePaperclip()
    noticed, _, _ = hold(pc, 70, log='{"ts":"2026-12-14T18:10:55.069Z","stream":"stdout","chunk":"[paperclip] Execution '
                                     'workspace reuse freshness action \\"replace\\" because execution workspace '
                                     'configuration changed: environment.\\n","seq":1}\n')
    unseen, _, _ = hold(pc, 71, log='{"chunk":"[paperclip] starting\\n"}\n')
    pc.run_records[uid(1071)]["lastOutputBytes"] = 4096
    bridge = bb.Bridge(pc, folder(tmp, "notice"), "https://paperclip.example/LAB", hold_grace=0)
    bridge.channels = [FakeChannel("Telegram")]
    await bridge.pass_once()
    evidence = pc.resolves[0][1]["executionReconciliation"]["outcomeEvidence"] if pc.resolves else ""
    check("a hold whose stopped run logged only Paperclip's own notices is cleared",
          [i for i, _ in pc.resolves] == [noticed] and ", its log has only Paperclip's own notices, and it left no "
                                                        "comments on LAB-70." in evidence)
    check("  ...but not when the run wrote more than its log shows",
          bridge.verdicts[unseen]["why"] == "the run it stopped wrote a log")
    check("agent_lines keeps the agent's lines and anything that isn't a log entry",
          bb.agent_lines('{"chunk":"[paperclip] a\\nhello\\n"}\n\nnot json\n[1]\n{"chunk":"[paperclip] b"}\n')
          == ["hello", "not json", "[1]"])

    # A hold Paperclip lifts by itself, as it did twice on LAB-226 while it
    # handed the issue between agents: never Justin's.
    pc = FakePaperclip()
    handing, _, lifted = hold(pc, 90, by_user=True, cause="execution_owner_active")
    lasting, _, stays = hold(pc, 91, by_user=True, cause="execution_owner_active")
    tg = FakeChannel("Telegram")
    bridge = bb.Bridge(pc, folder(tmp, "grace"), "https://paperclip.example/LAB")
    bridge.channels = [tg]
    await bridge.pass_once()
    until = bb.when(bridge.state["holds"][lifted]["seen"]) + datetime.timedelta(seconds=bb.HOLD_GRACE)
    check("a new hold that isn't the narrow case waits HOLD_GRACE before it's Justin's: no ping yet",
          bridge.verdicts[handing]["verdict"] == "settling" and pings(tg) == [] and pc.resolves == [])
    check("  ...its status message says so, and when it becomes his",
          f"Now: Held by Paperclip, seeing if it lifts it itself\nNext: it needs you if it's still held at {until:%H:%M} UTC"
          in texts(tg, bb.token_of(f"s:{handing}"))[-1])
    check("  ...and the bridge looks again when the grace is up", bridge.due is not None and bridge.due <= until)
    pc.issues[handing].update(executionBlocker=None, activeRecoveryAction=None, status="in_progress")
    await bridge.pass_once()
    check("a hold Paperclip lifts within the grace never pings, and is forgotten",
          pings(tg) == [] and lifted not in bridge.state["holds"] and stays in bridge.state["holds"])
    bridge.state["holds"][stays]["seen"] = bb.iso(bb.now() - datetime.timedelta(seconds=bb.HOLD_GRACE + 1))
    await bridge.pass_once()
    check("one that outlasts the grace is Justin's, with one ping",
          pings(tg) == ["LAB-91 is held and needs you: Paperclip holds it for execution_owner_active."])

    # Paperclip refusing the clear: tried again, then left to Justin.
    pc = FakePaperclip()
    stuck, _, _ = hold(pc, 67, by_user=True)
    pc.refuse_resolve = "Active recovery action not found"
    tg = FakeChannel("Telegram")
    bridge = bb.Bridge(pc, folder(tmp, "refused"), "https://paperclip.example/LAB", hold_grace=0)
    bridge.channels = [tg]
    for _ in range(4):
        await bridge.pass_once()
    check("a clear Paperclip refuses is tried three times, then left to Justin",
          len(pc.resolves) == 3 and bridge.verdicts[stuck]["verdict"] == "needs" and not bridge.errors
          and pings(tg) == ["LAB-67 is held and needs you: clearing it failed: POST "
                            f"/api/issues/{stuck}/recovery-actions/resolve: HTTP 409 Active recovery action not found."])


async def status_tests(tmp):
    pc = FakePaperclip()
    policy = {"stages": [{"id": "s1", "type": "review", "participants": [{"type": "agent", "agentId": DESIGNER}]},
                         {"id": "s2", "type": "review", "participants": [{"type": "agent", "agentId": REVIEWER}]}]}
    filed = pc.issue(70, status="todo", by_user=True, title="Build the site", workMode="planning",
                     assigneeAgentId=COORDINATOR, executionPolicy=policy)
    pc.issue(71, status="todo")
    pc.issue(77, status="blocked", by_user=True, archivedAt="2026-11-03T17:55:15Z")
    pc.issue(78, status="blocked", by_user=True, title="Smoke test 1212abcd: researcher asks the board")
    pc.issue(79, status="todo", by_user=True, title="Phyle site bake-off: entry", kvLabels={"eval": "phyle-site"})
    tg = FakeChannel("Telegram")
    bridge = bb.Bridge(pc, tmp, "https://paperclip.example/LAB")
    bridge.channels = [tg]
    await bridge.pass_once()
    token = bb.token_of(f"s:{filed}")
    check("an issue a person filed gets one status message, quietly, with a link and no buttons; an agent's, an "
          "archived one, a smoke test's and an eval run's get none",
          [c["token"] for c in tg.sent] == [token] and tg.sent[0]["quiet"] and tg.sent[0]["rows"] == []
          and tg.sent[0]["url"] == "https://paperclip.example/LAB/issues/LAB-70")
    first = tg.sent[0]["text"]
    check("it has the title, what's happening now and since when, and what's next",
          first.startswith("LAB-70 · Build the site\nNow: Planning: Coordinator, since ")
          and first.endswith(" UTC\nNext: you confirm the plan, then it's built"))
    await bridge.pass_once()
    check("a pass with nothing new sends and edits nothing", len(tg.sent) == 1 and tg.edits == [])

    asked = pc.ask(5, filed, "request_confirmation", {"version": 1, "prompt": "Approve the plan?"}, title="Approve the plan")
    await bridge.pass_once()
    check("a card shows as waiting on Justin, in the same message",
          texts(tg, token)[-1].split("\n")[1:] == ["Now: Waiting on you: Approve the plan",
                                                    "Next: Researcher carries on once you answer"]
          and len([c for c in tg.sent if c["token"] == token]) == 1)
    pc.interactions[asked]["status"] = "accepted"

    pc.issues[filed].update(workMode="standard", assigneeAgentId=CODEX)
    await bridge.pass_once()
    check("a todo with nothing running yet waits for its agent to start",
          texts(tg, token)[-1].split("\n")[1].startswith("Now: Waiting for Codex to start, since "))
    pc.issues[filed].update(status="in_progress", activeRun={"id": "r1", "status": "running", "agentId": CODEX})
    await bridge.pass_once()
    building = texts(tg, token)[-1]
    check("building says who and since when, and the reviews to come",
          building.split("\n")[1].startswith("Now: Building: Codex, since ")
          and building.split("\n")[2] == "Next: design review by Designer, then code review by Reviewer, then it's done")
    edits = len(tg.edits)
    await bridge.pass_once()
    check("  ...and isn't edited again while it's the same", len(tg.edits) == edits)

    pc.issues[filed]["workProducts"] = [{"type": "pull_request", "url": "https://github.com/x/y/pull/3",
                                         "status": "ready_for_review", "isPrimary": True}]
    await bridge.pass_once()
    check("the PR shows once there is one",
          texts(tg, token)[-1].split("\n")[2:] == [
              "Next: design review by Designer, then code review by Reviewer, then it's ready for you to land PR 3",
              "PR 3: https://github.com/x/y/pull/3"])

    tg.edit_error = "Bad Request: message to edit not found"
    pc.issues[filed]["title"] = "Build the site, with a roadmap"
    await bridge.pass_once()
    tg.edit_error = None
    await bridge.pass_once()
    check("a status message deleted in the chat is sent again, quietly",
          [c["quiet"] for c in tg.sent if c["token"] == token] == [True, True]
          and texts(tg, token)[1].startswith("LAB-70 · Build the site, with a roadmap\n"))

    again = bb.Bridge(pc, tmp, "https://paperclip.example/LAB")
    tg2 = FakeChannel("Telegram")
    again.channels = [tg2]
    await again.pass_once()
    check("after a restart the message isn't sent again", tg2.sent == [] and tg2.edits == [])

    pc.issues[filed].update(status="in_review", activeRun=None, executionState={
        "status": "pending", "currentStageId": "s1", "currentStageType": "review",
        "currentParticipant": {"type": "agent", "agentId": DESIGNER}})
    await again.pass_once()
    review = texts(tg2, token)[-1].split("\n")
    check("a design review names the Designer, and what's after it",
          review[1].startswith("Now: In design review by Designer, since ")
          and review[2] == "Next: code review by Reviewer, then it's ready for you to land PR 3")
    pc.issues[filed]["executionState"].update(currentStageId="s2", currentParticipant={"type": "agent", "agentId": REVIEWER})
    await again.pass_once()
    review = texts(tg2, token)[-1].split("\n")
    check("a code review names its reviewer", review[1].startswith("Now: In code review by Reviewer, since ")
          and review[2] == "Next: it's ready for you to land PR 3")

    pc.issues[filed].update(status="done", executionState={"status": "completed"})
    await again.pass_once()
    check("done is the last edit, and a new message that buzzes says it's ready to land, with the link",
          texts(tg2, token)[-1].split("\n")[1:3] == ["Now: Done", "Next: you land PR 3"]
          and pings(tg2) == ["LAB-70 is ready to land: PR 3 https://github.com/x/y/pull/3"]
          and tg2.sent[-1]["url"] == "https://paperclip.example/LAB/issues/LAB-70")
    check("  ...and then the issue is dropped", filed not in again.state["issues"])
    sent, edits = len(tg2.sent), len(tg2.edits)
    await again.pass_once()
    check("  ...so nothing more goes for it", len(tg2.sent) == sent and len(tg2.edits) == edits)

    gone = pc.issue(72, status="todo", by_user=True)
    dropped = pc.issue(73, status="in_progress", by_user=True)
    await again.pass_once()
    pc.issues[gone]["status"] = "cancelled"
    del pc.issues[dropped]
    await again.pass_once()
    check("a cancelled issue says so, without a ping, and is dropped",
          texts(tg2, bb.token_of(f"s:{gone}"))[-1].split("\n")[1] == "Now: Cancelled" and len(pings(tg2)) == 1
          and gone not in again.state["issues"])
    check("one deleted from Paperclip says it's gone, and is dropped",
          texts(tg2, bb.token_of(f"s:{dropped}"))[-1].split("\n")[1] == "Now: Gone from Paperclip"
          and dropped not in again.state["issues"])
    archived = pc.issue(76, status="in_progress", by_user=True)
    await again.pass_once()
    shown = texts(tg2, bb.token_of(f"s:{archived}"))
    pc.issues[archived]["archivedAt"] = "2026-12-14T03:00:00Z"
    await again.pass_once()
    check("one archived since is dropped, its message left as it was",
          len(shown) == 1 and texts(tg2, bb.token_of(f"s:{archived}")) == shown and archived not in again.state["issues"])
    status = json.loads((pathlib.Path(tmp) / "status.json").read_text())
    check("status.json lists the issues being followed", status["issues"] == [])
    check("every call the status messages made is in ROUTES", all(bb.allowed(m, p) for m, p, _ in pc.calls))


async def handoff_tests(tmp):
    """LAB-225's shape: the coordinator files the work as an issue of its own
    under Justin's, and blocks his on it."""
    pc = FakePaperclip()
    child = uid(81)
    parent = pc.issue(80, status="blocked", by_user=True, title="Make the page", assigneeAgentId=COORDINATOR,
                      blockedBy=[{"id": child, "identifier": "LAB-81", "status": "in_progress"}])
    pc.issue(81, status="in_progress", parentId=parent, title="Choose a look, then build it", assigneeAgentId=CODEX,
             workMode="planning")
    pc.issue(82, status="in_progress", parentId=uid(71), assigneeAgentId=CODEX)
    pc.issue(71, status="todo")
    tg = FakeChannel("Telegram")
    bridge = bb.Bridge(pc, tmp, "https://paperclip.example/LAB")
    bridge.channels = [tg]
    await bridge.pass_once()
    check("an agent's issue under one Justin filed gets its own status message; one under an agent's gets none",
          sorted(c["token"] for c in tg.sent) == sorted([bb.token_of(f"s:{parent}"), bb.token_of(f"s:{child}")]))
    shown = texts(tg, bb.token_of(f"s:{child}"))[-1].split("\n")
    check("  ...which says where the work is",
          shown[0] == "LAB-81 · Choose a look, then build it" and shown[1].startswith("Now: Planning: Codex, since "))
    check("  ...and Justin's says what it waits on, not just that it's blocked",
          texts(tg, bb.token_of(f"s:{parent}"))[-1].split("\n")[1:3] == [
              "Now: Waiting on LAB-81", "Next: LAB-81 has its own message; Coordinator carries on once it is done"])
    pc.issues[child].update(status="done", workProducts=[{"type": "pull_request", "url": "https://github.com/x/y/pull/4",
                                                          "status": "ready_for_review", "isPrimary": True}])
    pc.issues[parent]["blockedBy"][0]["status"] = "done"
    await bridge.pass_once()
    check("when the agent's issue is done with a PR, that's the one that says it's ready to land",
          pings(tg) == ["LAB-81 is ready to land: PR 4 https://github.com/x/y/pull/4"]
          and texts(tg, bb.token_of(f"s:{child}"))[-1].split("\n")[1] == "Now: Done"
          and child not in bridge.state["issues"])
    check("every call following the hand-off made is in ROUTES", all(bb.allowed(m, p) for m, p, _ in pc.calls))


async def directions_tests(tmp):
    """A new look's shape: the writer's issue under Justin's, waiting on a
    directions issue under it, by another lane."""
    pc = FakePaperclip()
    look, directions = uid(91), uid(92)
    pc.issue(90, status="blocked", by_user=True, title="Make the site", assigneeAgentId=COORDINATOR,
             blockedBy=[{"id": look, "identifier": "LAB-91", "status": "blocked"}])
    pc.issue(91, status="blocked", parentId=uid(90), title="Make the site's look", assigneeAgentId=DESIGNER,
             workMode="planning", blockedBy=[{"id": directions, "identifier": "LAB-92", "status": "in_progress"}])
    pc.issue(92, status="in_progress", parentId=look, title="Directions for LAB-91", assigneeAgentId=CODEX,
             kvLabels={"directions": "LAB-91"})
    tg = FakeChannel("Telegram")
    bridge = bb.Bridge(pc, tmp, "https://paperclip.example/LAB")
    bridge.channels = [tg]
    await bridge.pass_once()
    check("directions two levels under Justin's issue get their own status message",
          bb.token_of(f"s:{directions}") in [c["token"] for c in tg.sent]
          and texts(tg, bb.token_of(f"s:{directions}"))[-1].split("\n")[0] == "LAB-92 · Directions for LAB-91")
    check("  ...and the writer's says it waits on them",
          texts(tg, bb.token_of(f"s:{look}"))[-1].split("\n")[1] == "Now: Waiting on LAB-92")
    pc.issues[directions].update(status="done")
    pc.issues[look]["blockedBy"][0]["status"] = "done"
    await bridge.pass_once()
    check("  ...and done directions, with no pull request, end without a ping",
          texts(tg, bb.token_of(f"s:{directions}"))[-1].split("\n")[1] == "Now: Done" and not pings(tg))


def shot(pc, n, title, run, kind="image/png"):
    attachment = uid(4000 + n)
    pc.attachments[attachment] = (f"image {n}".encode(), kind)
    return {"type": "artifact", "createdByRunId": run, "title": title, "createdAt": f"2026-12-14T01:18:{n:02d}Z",
            "metadata": {"attachmentId": attachment, "contentType": kind, "byteSize": 7,
                         "originalFilename": f"shot {n}.png"}}


async def album_tests(tmp):
    pc = FakePaperclip()
    issue = pc.issue(80, status="in_progress")
    run, other = uid(3080), uid(3081)
    pc.issues[issue]["workProducts"] = [
        shot(pc, 2, "Home at 1440 px", run), shot(pc, 1, "Home at 390 px", run), shot(pc, 3, "From another run", other),
        shot(pc, 4, "Notes", run, kind="application/pdf"), shot(pc, 5, "Logo", run, kind="image/svg+xml"),
        shot(pc, 9, "Home's motion at 1440 px", run, kind="video/mp4"),
        {"type": "pull_request", "url": "https://github.com/x/y/pull/4", "createdByRunId": run}]
    card = pc.ask(1, issue, "ask_user_questions", question("Which direction?"), sourceRunId=run)
    plain = pc.ask(2, issue, "request_confirmation", {"version": 1, "prompt": "Go on?"}, sourceRunId=uid(3082))
    tg = FakeChannel("Telegram")
    bridge = bb.Bridge(pc, tmp, "https://paperclip.example/LAB")
    bridge.channels = [tg]
    await bridge.pass_once()
    check("a card whose run attached images gets them just before it, as one album, oldest first",
          tg.order == [("album", 3), ("send", bb.token_of(f"i:{card}")), ("send", bb.token_of(f"i:{plain}"))]
          and [i["data"] for i in tg.albums[0]] == [b"image 1", b"image 2", b"image 9"])
    check("  ...captioned with the issue and each image's title",
          [i["caption"] for i in tg.albums[0]] == ["LAB-80 · Home at 390 px", "Home at 1440 px", "Home's motion at 1440 px"])
    check("  ...leaving out another run's, and what Telegram can't show, but keeping a film",
          [i["type"] for i in tg.albums[0]] == ["image/png", "image/png", "video/mp4"])
    await bridge.pass_once()
    check("the album goes once", len(tg.albums) == 1)
    check("every call for the album is in ROUTES", all(bb.allowed(m, p) for m, p, _ in pc.calls)
          and ("GET", f"/api/attachments/{uid(4001)}/content", None) in pc.calls)

    # LAB-226's way: the images in a comment of the run that asked.
    pc = FakePaperclip()
    issue = pc.issue(83, status="in_progress")
    run = uid(3083)
    for n in (6, 7, 8):
        pc.attachments[uid(4000 + n)] = (f"image {n}".encode(), "image/png")
    pc.comments[issue] = [
        {"id": "c2", "createdByRunId": run, "createdAt": "2026-12-14T02:54:29Z",
         "body": f"## A\n\n![A at 390 px](/api/attachments/{uid(4006)}/content)\n"
                 f"![A at 1440 px](/api/attachments/{uid(4007)}/content)\n\nPick one in the card."},
        {"id": "c1", "createdByRunId": uid(3084), "createdAt": "2026-12-14T02:50:00Z",
         "body": f"![older](/api/attachments/{uid(4008)}/content)"}]
    card = pc.ask(3, issue, "ask_user_questions", question("Which look?"), sourceRunId=run)
    tg = FakeChannel("Telegram")
    bridge = bb.Bridge(pc, folder(tmp, "comments"), "https://paperclip.example/LAB")
    bridge.channels = [tg]
    await bridge.pass_once()
    check("images in the asking run's comment go as the album too, in the comment's order, captioned by their alt text",
          tg.order == [("album", 2), ("send", bb.token_of(f"i:{card}"))]
          and [i["data"] for i in tg.albums[0]] == [b"image 6", b"image 7"]
          and [i["caption"] for i in tg.albums[0]] == ["LAB-83 · A at 390 px", "A at 1440 px"])
    reads = len([c for c in pc.calls if c[1].startswith(f"/api/issues/{issue}/comments")])
    await bridge.pass_once()
    check("  ...and the comments are read once, for the new card",
          reads == 1 and len([c for c in pc.calls if c[1].startswith(f"/api/issues/{issue}/comments")]) == 1
          and len(tg.albums) == 1)

    # Through Telegram: one silent album, or one photo, uploaded with the call.
    api = FakeTelegramApi()
    telegram = bb.Telegram(api, str(JUSTIN_TG), bb.Bridge(FakePaperclip(), folder(tmp, "tg")))
    images = [{"name": "home 390.png", "type": "image/png", "data": b"a", "caption": "LAB-80 · Home"},
              {"name": None, "type": "image/jpeg", "data": b"b", "caption": "Wide"}]
    refs = await telegram.send_album(images)
    method, params, files = api.uploads[-1]
    check("Telegram gets the images as one album that doesn't buzz, uploaded with it",
          method == "sendMediaGroup" and params["disable_notification"] is True and len(refs) == 2
          and [(m["type"], m["media"], m["caption"]) for m in params["media"]]
          == [("photo", "attach://image0", "LAB-80 · Home"), ("photo", "attach://image1", "Wide")]
          and files == {"image0": ("home_390.png", b"a", "image/png"), "image1": ("image-2.jpeg", b"b", "image/jpeg")})
    await telegram.send_album(images[:1])
    method, params, files = api.uploads[-1]
    check("one image goes as a photo", method == "sendPhoto" and set(files) == {"photo"} and params["caption"] == "LAB-80 · Home")
    film = {"name": "home 1440.mp4", "type": "video/mp4", "data": b"f", "caption": "Motion"}
    await telegram.send_album(images + [film])
    method, params, files = api.uploads[-1]
    check("a film goes in the album as a video", method == "sendMediaGroup"
          and [m["type"] for m in params["media"]] == ["photo", "photo", "video"]
          and files["image2"] == ("home_1440.mp4", b"f", "video/mp4"))
    await telegram.send_album([film])
    method, params, files = api.uploads[-1]
    check("one film goes as a video", method == "sendVideo" and set(files) == {"video"})
    api.refuse_photos = True
    await telegram.send_album(images)
    check("images Telegram won't take as photos go as files",
          [(m, [x["type"] for x in p["media"]]) for m, p, _ in api.uploads[-2:]]
          == [("sendMediaGroup", ["photo", "photo"]), ("sendMediaGroup", ["document", "document"])])
    await telegram.send({"token": "s1", "text": "LAB-80", "brief": None, "status": None, "rows": [], "url": None, "quiet": True})
    await telegram.send({"token": "p1", "text": "LAB-80 is ready to land", "brief": None, "status": None, "rows": [], "url": None})
    sends = api.called("sendMessage")
    check("a status message is sent without a buzz, a ping with one",
          sends[-2]["disable_notification"] is True and "disable_notification" not in sends[-1])

    # The real client: a multipart upload any server can read.
    got = {}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            got["type"] = self.headers["Content-Type"]
            got["body"] = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            body = json.dumps({"ok": True, "result": [{"message_id": 9, "chat": {"id": JUSTIN_TG}}]}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    bb.TelegramApi("123:abc", f"http://127.0.0.1:{server.server_port}")(
        "sendMediaGroup", {"chat_id": JUSTIN_TG, "media": [{"type": "photo", "media": "attach://image0"}],
                           "disable_notification": True}, files={"image0": ("a.png", b"\x89PNG", "image/png")})
    server.shutdown()
    message = email.parser.BytesParser(policy=email.policy.HTTP).parsebytes(
        b"Content-Type: " + got["type"].encode() + b"\r\n\r\n" + got["body"])
    parts = {part.get_param("name", header="content-disposition"): part for part in message.iter_parts()}
    check("the real client sends multipart form data with the fields and the file",
          got["type"].startswith("multipart/form-data; boundary=") and parts["chat_id"].get_content() == str(JUSTIN_TG)
          and json.loads(parts["media"].get_content()) == [{"type": "photo", "media": "attach://image0"}]
          and parts["disable_notification"].get_content() == "true"
          and parts["image0"].get_filename() == "a.png" and parts["image0"].get_content_type() == "image/png"
          and parts["image0"].get_content() == b"\x89PNG")


def routes_tests():
    a, b = uid(1), uid(2)
    for method, path in [("GET", f"/api/heartbeat-runs/{a}"), ("GET", f"/api/heartbeat-runs/{a}/log"),
                         ("GET", f"/api/issues/{a}/comments?order=desc&limit=100"),
                         ("POST", f"/api/issues/{a}/recovery-actions/resolve"), ("GET", f"/api/attachments/{a}/content")]:
        check(f"ROUTES allows {method} {path.split('?')[0]}", bb.allowed(method, path))
    for method, path in [("POST", f"/api/issues/{a}/recovery-actions/confirm-owner-gone"),
                         ("POST", f"/api/issues/{a}/comments"), ("DELETE", f"/api/attachments/{a}"),
                         ("GET", f"/api/heartbeat-runs/{a}/provider-trace"), ("POST", f"/api/heartbeat-runs/{a}/cancel"),
                         ("GET", f"/api/attachments/{a}/content/../../{b}")]:
        check(f"ROUTES refuses {method} {path}", not bb.allowed(method, path))


async def nudge_tests(tmp):
    """A nudge (paperclip-events' SIGHUP) starts a pass at once, and one
    during a pass makes exactly one more."""
    bridge = bb.Bridge(FakePaperclip(), tmp, poll=60)
    passes = []
    gate = asyncio.Event()

    async def counted():
        passes.append(len(passes))
        if len(passes) == 2:
            await gate.wait()

    bridge.pass_once = counted
    task = asyncio.create_task(bridge.run())
    for _ in range(50):
        await asyncio.sleep(0.01)
    check("it reads once as it starts, then waits for the poll", passes == [0])
    bridge.nudge()
    for _ in range(50):
        await asyncio.sleep(0.01)
    check("a nudge reads at once, not at the next poll", len(passes) == 2)
    bridge.nudge()
    bridge.nudge()
    gate.set()
    for _ in range(50):
        await asyncio.sleep(0.01)
    check("nudges during a pass make exactly one more", len(passes) == 3)
    task.cancel()

    # A pass that went wrong, like one while Telegram was out of reach, tries again
    # after the retry, not the poll; a clean one waits for the poll again.
    bridge = bb.Bridge(FakePaperclip(), tmp, poll=60, retry=0.3)
    passes = []

    async def troubled():
        passes.append(len(passes))
        bridge.errors = ["Telegram: no answer from Telegram for 2 minutes"] if len(passes) == 1 else []

    bridge.pass_once = troubled
    task = asyncio.create_task(bridge.run())
    await asyncio.sleep(0.7)
    check("a pass that went wrong tries again after the retry, and a clean one waits for the poll", passes == [0, 1])
    task.cancel()

    async def broken():
        passes.append(len(passes))
        raise RuntimeError("boom")

    passes = []
    bridge.pass_once = broken
    task = asyncio.create_task(bridge.run())
    await asyncio.sleep(0.45)
    check("a pass that raised tries again after the retry", len(passes) == 2)
    task.cancel()


def stalled_review(pc, n, participant=REVIEWER, active=None, stage="review", by_user=False, version=4,
                   writer_ran="2026-12-13T07:56:56Z"):
    issue = pc.issue(n, status="in_review")
    pc.issues[issue].update(statusVersion=version, activeRun=active, executionState={
        "status": "pending", "currentStageId": f"s{n}", "currentStageType": stage,
        "currentParticipant": {"type": "user", "userId": "u1", "agentId": None} if by_user
        else {"type": "agent", "agentId": participant, "userId": None},
        "returnAssignee": {"type": "agent", "agentId": CODEX, "userId": None}})
    pc.runs.append({"id": f"w{n}", "agentId": CODEX, "issueId": issue, "createdAt": writer_ran})
    return issue


async def review_tests(tmp):
    pc = FakePaperclip()
    stranded = stalled_review(pc, 20)
    stalled_review(pc, 21, active={"id": "r", "status": "running"})
    reviewed = stalled_review(pc, 22)
    pc.runs.append({"id": "rv22", "agentId": REVIEWER, "issueId": reviewed, "createdAt": "2026-12-13T07:58:00Z"})
    asked = stalled_review(pc, 23)
    pc.ask(30, asked, "ask_user_questions", question())
    stalled_review(pc, 24, by_user=True)
    approval = stalled_review(pc, 25, stage="approval")
    # Paperclip skips the first wake: the writer's lease is still held.
    pc.wake_answers = [{"status": "skipped", "reason": "execution_reconciliation_required", "message": "lease held"}]

    bridge = bb.Bridge(pc, tmp, "https://paperclip.example/LAB", grace=0, rewake=0)
    await bridge.pass_once()
    woken = {body["payload"]["issueId"]: (agent, body) for agent, body in pc.wakes}
    check("a review Paperclip forgot wakes its agent, with the stage's reason",
          set(woken) == {stranded, approval} and woken[stranded][0] == REVIEWER
          and woken[stranded][1] == {"source": "assignment", "triggerDetail": "system",
                                     "reason": "execution_review_requested",
                                     "payload": {"issueId": stranded, "mutation": "update"}}
          and woken[approval][1]["reason"] == "execution_approval_requested")
    check("  ...but not one with a run going, one its agent already ran on, one waiting on Justin, "
          "or one waiting on a person", len(pc.wakes) == 2)
    check("  ...and a wake that works isn't a problem", not bridge.errors)

    await bridge.pass_once()
    check("a wake Paperclip skipped is tried again", [b["payload"]["issueId"] for _, b in pc.wakes[2:]] == [stranded])
    await bridge.pass_once()
    check("each stage is woken once", len(pc.wakes) == 3)
    status = json.loads((pathlib.Path(tmp) / "status.json").read_text())
    check("status.json lists what it woke", {(w["issue"], w["tries"]) for w in status["woken"]} == {("LAB-20", 2), ("LAB-25", 1)})

    again = bb.Bridge(pc, tmp, "https://paperclip.example/LAB", grace=0, rewake=0)
    await again.pass_once()
    check("a restart doesn't wake again", len(pc.wakes) == 3)

    pc.issues[stranded]["statusVersion"] = 6
    pc.runs.append({"id": "w20b", "agentId": CODEX, "issueId": stranded, "createdAt": "2026-12-13T08:30:00Z"})
    await again.pass_once()
    check("a new round of review is woken again", [b["payload"]["issueId"] for _, b in pc.wakes[3:]] == [stranded])

    pc.issues[approval]["status"] = "done"
    await again.pass_once()
    check("an issue that leaves review is forgotten",
          not any(k.startswith(approval) for k in json.loads((pathlib.Path(tmp) / "state.json").read_text())["reviews"]))


async def grace_tests(tmp):
    pc = FakePaperclip()
    stalled_review(pc, 40)
    bridge = bb.Bridge(pc, tmp, "https://paperclip.example/LAB", grace=90, rewake=120)
    await bridge.pass_once()
    seen = next(iter(bridge.state["reviews"].values()))["seen"]
    check("a review is given time for Paperclip's own wake", pc.wakes == [])
    check("  ...and the bridge reads again when that's up", bridge.due == bb.when(seen) + datetime.timedelta(seconds=90))
    for entry in bridge.state["reviews"].values():
        entry["seen"] = "2026-12-13T07:00:00Z"
    await bridge.pass_once()
    check("  ...and woken once that's gone by", len(pc.wakes) == 1 and bridge.due is None)


def main():
    with tempfile.TemporaryDirectory() as tmp:
        run(core_tests(tmp))
    with tempfile.TemporaryDirectory() as tmp:
        run(review_tests(tmp))
    with tempfile.TemporaryDirectory() as tmp:
        run(grace_tests(tmp))
    with tempfile.TemporaryDirectory() as tmp:
        run(form_tests(tmp))
    with tempfile.TemporaryDirectory() as tmp:
        run(nudge_tests(tmp))
    with tempfile.TemporaryDirectory() as tmp:
        run(telegram_tests(tmp))
    with tempfile.TemporaryDirectory() as tmp:
        run(hold_tests(tmp))
    with tempfile.TemporaryDirectory() as tmp:
        run(review_hold_tests(tmp))
    with tempfile.TemporaryDirectory() as tmp:
        run(status_tests(tmp))
    with tempfile.TemporaryDirectory() as tmp:
        run(handoff_tests(tmp))
        run(directions_tests(folder(tmp, "directions")))
    with tempfile.TemporaryDirectory() as tmp:
        run(album_tests(tmp))
    routes_tests()
    if failures:
        sys.exit(f"{len(failures)} failed")
    print("all passed")


if __name__ == "__main__":
    main()

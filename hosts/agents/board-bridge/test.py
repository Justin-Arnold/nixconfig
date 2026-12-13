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

usage: test.py <board-bridge.py>
"""
import asyncio
import copy
import datetime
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

    def issue(self, n, status="blocked"):
        self.issues[uid(n)] = {"id": uid(n), "identifier": f"LAB-{n}", "title": f"Issue {n}", "status": status,
                               "assigneeAgentId": RESEARCHER}
        return uid(n)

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
            return [{"id": RESEARCHER, "name": "Researcher"}, {"id": REVIEWER, "name": "Reviewer"}, {"id": CODEX, "name": "Codex"}]
        if route == f"/api/companies/{COMPANY}/heartbeat-runs":
            return list(self.runs)
        if parts[:2] == ["api", "agents"] and parts[3:] == ["wakeup"]:
            self.wakes.append((parts[2], body))
            return self.wake_answers.pop(0) if self.wake_answers else {"id": "w", "status": "queued"}
        if route == f"/api/companies/{COMPANY}/issues":
            statuses = dict(p.split("=") for p in query.split("&"))["status"].split(",")
            # As Paperclip's list does: no execution state, which only the issue itself has.
            return [{**i, "executionState": None} for i in self.issues.values() if i["status"] in statuses]
        if parts[:2] == ["api", "issues"] and len(parts) == 3:
            return copy.deepcopy(self.issues[parts[2]])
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
        self.sent, self.edits = [], []
        self.down = None

    async def send(self, card):
        self.sent.append(card)
        return [1, len(self.sent)]

    async def edit(self, ref, card):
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
        self.next_id = 100

    def __call__(self, method, params, timeout=30):
        self.calls.append((method, copy.deepcopy(params)))
        if method == "sendMessage":
            self.next_id += 1
            return {"message_id": self.next_id, "chat": {"id": params["chat_id"], "type": "private"}}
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
    if failures:
        sys.exit(f"{len(failures)} failed")
    print("all passed")


if __name__ == "__main__":
    main()

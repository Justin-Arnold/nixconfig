#!/usr/bin/env python3
"""board-bridge: what waits on the board in Paperclip, as Telegram DMs
that Justin answers with a tap.

A long-running service on the agents host (hosts/agents/board-bridge.nix).
It reads, with a board key, whenever paperclip-events sends it SIGHUP
because something changed in Paperclip, every POLL_SECONDS anyway, and
20 seconds after a pass that went wrong:

- the pending interactions on open issues that aren't addressed to an
  agent: questions, confirmations and checkbox confirmations; and
- the pending approvals.

Each new one goes to every channel that's on, as a DM with buttons and a
link to it in Paperclip. A question with one question, single or multiple
choice, a confirmation, a checkbox confirmation and every approval get
buttons. So does a card with two to MAX_QUESTIONS questions, a row of
buttons each: presses there only mark a pick, and Submit sends every
answer at once. Anything else, like a card with more questions or a tool
action to confirm, gets the link alone. A press answers in Paperclip as
Justin, the same as the board's own buttons, so an agent that asked with
wake_assignee wakes. Text, like an "Other" answer or a reason to reject,
comes as a reply in Telegram.

Only presses and replies from TELEGRAM_USER in a DM count.
Everything else is logged and ignored. Agents write the question text, so
it goes out as plain text, never parsed as Markdown, and trimmed.

When an item is answered anywhere, every copy is edited to say where and
what, and its buttons go. STATE_DIR/state.json keeps what was sent where,
so a restart doesn't send twice. STATE_DIR/status.json says when a pass
last worked, what last went wrong, what's waiting and where it went, and
how many answers came from each channel, for agent-watch's BridgeStale and
for comparing the channels. Neither holds a secret.

It also wakes the agent of a review or approval stage that Paperclip
forgot. When Claude Code, Codex or Grok Build sets its issue done, its run
still holds its workbench lease, and Paperclip 2026.1207 skips the
reviewer's wake for that and never tries again. So an issue in review,
waiting on an agent with nothing running and nothing asked of Justin, whose
agent hasn't run on it since the writer's last run began, gets its agent
woken once it's been so for REVIEW_GRACE. If Paperclip skips that wake too,
it tries again every REWAKE. Each stage is woken once, by the issue's
status version. paperclip-events nudges the bridge when a run ends, which
is when a review is left like this, and the bridge reads again when one
comes due rather than waiting for its next poll.

It clears Paperclip's own holds when that's safe. After Paperclip stops a
run of its own it can hold the issue (an execution blocker with a recovery
action for the board), and nothing runs on it until someone resolves the
hold. The bridge resolves it only when all of these are true:

- the hold is for a run to reconcile (RECONCILE), and its recovery action
  is the board's;
- Paperclip started that run itself (automation), it lasted under
  QUICK_RUN seconds, its log is empty or holds only Paperclip's own notices
  (lines starting NOTICE), and it left no comments;
- no question or confirmation is waiting on the issue. If one is, it waits
  for the answer, since clearing wakes the agent.

Then it resolves the hold as restored, with the issue back in todo and the
evidence built from those facts, and records the clear in status.json under
`cleared`.

A hold on a review stage is another case. Paperclip stops an agent's run
when the agent hands the issue on, and it can't pick a Hermes agent's run
up again. So when a Hermes reviewer asks for changes and the writer sends
the issue back, Paperclip holds the review on the reviewer's stopped run
(LAB-244's) and skips every wake. It can't go back to todo, which would
skip the stage, and Paperclip raises it again a second after it's resolved
any other way. The bridge clears it when:

- the hold is for a run to reconcile and its recovery action is the
  board's, as above, and no card is waiting and nothing is running;
- the run it stopped is the current reviewer's, on this issue, stopped as
  it handed the issue on (HANDED_ON);
- the writer has run on the issue since, so this is a new round;
- the bridge hasn't cleared a hold for that run CLEAR_TRIES times already.

Then it resolves the hold as restored, leaving the issue in review, and
wakes the reviewer in the same breath, before Paperclip can hold it again.
Anything else is Justin's once it has lasted HOLD_GRACE, since
Paperclip lifts some holds by itself while it hands an issue between agents:
agent-watch raises HeldByPaperclip.

Each issue a person filed gets one status message, from filing until it's
done or cancelled, unless it's archived, one of smoke-e2e's or an eval run
(they name their agent, and the bake-offs are blind), and so does
each issue an agent files under one of those, like the coordinator's
hand-off to the agent that builds it: its title, what's happening now and what's next, its
pull request, and a link. It's edited in place as the issue moves on, and
edits don't buzz. The phases are planning, waiting on Justin, building, in
review (design or code, by whom), held by Paperclip, and done. A new
message, which buzzes, goes only when Justin is needed and no card covers
it: when an issue is done with a pull request to land, and when a hold
needs him. state.json keeps each message under `issues`.

When the run that asked a card attached images, like design mockups, as
work products or in its comments, they go just before the card as an
album, so a pick works from a phone.

The board key can do anything the board can, so the code calls only the
routes in ROUTES and refuses any other.

Environment: PAPERCLIP_URL, PAPERCLIP_LINK (https://<host>/LAB),
COMPANY_PREFIX, STATE_DIR, POLL_SECONDS (20), TELEGRAM_USER, and
CREDENTIALS_DIRECTORY holding paperclip-key and telegram-token.
"""
import asyncio
import datetime
import hashlib
import json
import logging
import os
import pathlib
import re
import signal
import sys
import urllib.error
import urllib.request
import uuid

log = logging.getLogger("board-bridge")

ID = "[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
# Every call the bridge makes. The board key can do far more.
ROUTES = [
    ("GET", "/api/companies"),
    ("GET", "/api/companies/{id}/agents"),
    ("GET", "/api/companies/{id}/issues"),
    ("GET", "/api/companies/{id}/approvals"),
    ("GET", "/api/issues/{id}/interactions"),
    ("GET", "/api/approvals/{id}"),
    ("POST", "/api/issues/{id}/interactions/{id}/respond"),
    ("POST", "/api/issues/{id}/interactions/{id}/accept"),
    ("POST", "/api/issues/{id}/interactions/{id}/reject"),
    ("POST", "/api/approvals/{id}/approve"),
    ("POST", "/api/approvals/{id}/reject"),
    ("GET", "/api/issues/{id}"),
    ("GET", "/api/companies/{id}/heartbeat-runs"),
    ("POST", "/api/agents/{id}/wakeup"),
    ("GET", "/api/heartbeat-runs/{id}"),
    ("GET", "/api/heartbeat-runs/{id}/log"),
    ("GET", "/api/issues/{id}/comments"),
    ("POST", "/api/issues/{id}/recovery-actions/resolve"),
    ("GET", "/api/attachments/{id}/content"),
]
_ROUTES = [(method, re.compile(re.escape(path).replace(re.escape("{id}"), ID) + "$")) for method, path in ROUTES]
# How long a review waits on its agent before the bridge wakes it, and how
# long between wakes Paperclip skips. Its own wake starts a run in seconds.
REVIEW_GRACE = 90
REWAKE = 120
# Issues where a question can wait. Done and cancelled ones close theirs.
OPEN_ISSUE = "backlog,todo,in_progress,in_review,blocked"
APPROVAL_TYPES = {
    "hire_agent": "Hire an agent",
    "approve_ceo_strategy": "Strategy",
    "budget_override_required": "Budget override",
    "request_board_approval": "Board approval",
}
ANSWERED = {"answered", "accepted", "rejected", "approved"}
MAX_OPTIONS = 20
# A card of several questions gives each a row of up to five buttons, its
# options and "Other…", and Submit a row of its own. More doesn't read well
# on a phone.
MAX_QUESTIONS = 4
ROW = 5
# The hold the bridge clears, and how short the stopped run has to be.
RECONCILE = "legacy_execution_requires_reconciliation"
QUICK_RUN = 30
# How Paperclip's own lines in a run's log start. LAB-244's stopped run had
# one, about reusing the workspace, and nothing from the agent.
NOTICE = "[paperclip] "
# How a run ends when Paperclip stops it as its agent hands the issue on.
HANDED_ON = "issue_reassigned"
# Clears Paperclip refuses before the hold is left to Justin, and the most a
# reviewer's stopped run is cleared, since Paperclip holds it again.
CLEAR_TRIES = 3
# How long a hold has to last before it's Justin's. Paperclip holds an issue
# for a minute or so while it hands it between agents, then lifts it itself
# (LAB-226's, twice on 2026-12-14); the one the bridge clears goes at once.
HOLD_GRACE = 300
# The agent whose review stage is the design's; any other agent's is code.
DESIGNER = "Designer"
# The agent that routes issues and wraps them up; it never builds one.
COORDINATOR = "Coordinator"
# A pull request in one of these has nothing left to land.
LANDED = {"merged", "closed", "failed", "archived"}
# Images for a card: what Telegram shows as photos, and the short mp4 films
# page-film makes of a page's motion, at most ten an album, 10 MB each and
# 40 MB in all.
PHOTO_TYPES = {"image/png", "image/jpeg", "image/webp"}
MEDIA_TYPES = PHOTO_TYPES | {"video/mp4"}
ALBUM = 10
MAX_IMAGE = 10_000_000
ALBUM_BYTES = 40_000_000


class Failure(Exception):
    """Paperclip or a channel didn't do what was asked. The message never
    holds a key or a token."""


def now():
    return datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0)


def iso(moment):
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def trim(text, limit):
    text = str(text or "").strip()
    return text if len(text) <= limit else text[: limit - 1] + "…"


def line(text, limit):
    return trim(" ".join(str(text or "").split()), limit)


def agent_lines(log):
    """The lines of a run's log (one JSON entry a line, its text in "chunk")
    that aren't Paperclip's own notices. A line that isn't an entry counts."""
    lines = []
    for raw in log.splitlines():
        try:
            chunk = json.loads(raw).get("chunk") if raw.strip() else ""
        except (ValueError, AttributeError):
            chunk = None
        if not isinstance(chunk, str):
            lines.append(raw)
            continue
        lines += [part for part in chunk.splitlines() if part.strip() and not part.startswith(NOTICE)]
    return lines


def allowed(method, path):
    path = path.split("?")[0]
    return any(method == m and pattern.match(path) for m, pattern in _ROUTES)


def write_json(path, value, mode=0o600):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(value, indent=1, sort_keys=True))
    tmp.chmod(mode)
    tmp.replace(path)


class Paperclip:
    def __init__(self, base, key):
        self.base = base.rstrip("/")
        self.key = key

    def call(self, method, path, body=None):
        raw, _ = self.send(method, path, body)
        try:
            return json.loads(raw) if raw else None
        except ValueError:
            raise Failure(f"{method} {path.split('?')[0]} answered with something that isn't JSON") from None

    def fetch(self, path, limit):
        """A file's bytes and type, like an attachment's, up to limit bytes."""
        raw, kind = self.send("GET", path, accept="*/*", limit=limit)
        if len(raw) > limit:
            raise Failure(f"GET {path.split('?')[0]} is over {limit // 1_000_000} MB")
        return raw, kind

    def send(self, method, path, body=None, accept="application/json", limit=None):
        if not allowed(method, path):
            raise Failure(f"{method} {path.split('?')[0]} isn't a call the bridge makes")
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(self.base + path, data=data, method=method, headers={
            "Accept": accept, "Authorization": f"Bearer {self.key}",
            **({"Content-Type": "application/json"} if data is not None else {})})
        where = f"{method} {path.split('?')[0]}"
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                raw = resp.read() if limit is None else resp.read(limit + 1)
                kind = resp.headers.get_content_type()
        except urllib.error.HTTPError as err:
            raw = err.read(2000).decode(errors="replace")
            try:
                detail = json.loads(raw).get("error") or raw
            except (ValueError, AttributeError):
                detail = raw
            raise Failure(f"{where}: HTTP {err.code} {line(detail, 200).replace(self.key, '<key>')}") from None
        except (urllib.error.URLError, OSError) as err:
            raise Failure(f"{where}: can't reach Paperclip: {getattr(err, 'reason', err)}") from None
        return raw, kind


# What an item looks like on a phone.

def options_of(item):
    payload = item["payload"]
    if item["kind"] == "ask_user_questions":
        return payload["questions"][0].get("options") or []
    return payload.get("options") or []


def questions_of(item):
    return (item.get("payload") or {}).get("questions") or []


def form(item):
    """A card of several questions, answered all at once with Submit."""
    return item.get("type") == "interaction" and item["kind"] == "ask_user_questions" and len(questions_of(item)) > 1


def fits_a_row(question):
    options = question.get("options") or []
    return (question.get("selectionMode") in ("single", "multi") and question.get("id")
            and 1 <= len(options) <= ROW - (1 if question.get("allowOther") else 0))


def supported(item):
    """Whether buttons can answer it. Everything else gets the link."""
    payload = item.get("payload") or {}
    kind = item["kind"]
    if item["type"] == "approval":
        return True
    if kind == "ask_user_questions":
        questions = payload.get("questions") or []
        if len(questions) == 1:
            return (questions[0].get("selectionMode") in ("single", "multi")
                    and 1 <= len(questions[0].get("options") or []) <= MAX_OPTIONS)
        return (2 <= len(questions) <= MAX_QUESTIONS and all(fits_a_row(q) for q in questions)
                and len({q["id"] for q in questions}) == len(questions))
    if kind == "request_confirmation":
        return not payload.get("toolAction") and not payload.get("secretProposal")
    if kind == "request_checkbox_confirmation":
        return 1 <= len(payload.get("options") or []) <= MAX_OPTIONS
    return False


def multi(item):
    if item["kind"] == "request_checkbox_confirmation":
        return True
    return item["kind"] == "ask_user_questions" and item["payload"]["questions"][0].get("selectionMode") == "multi"


def default_selection(item):
    if item["type"] == "interaction" and item["kind"] == "request_checkbox_confirmation" and supported(item):
        return list(item["payload"].get("defaultSelectedOptionIds") or [])
    return []


def form_question(item, action):
    """The question (index, question) and, for an option press, the option
    (index, option) that a form action names: q<i>o<n> picks option n of
    question i, xq<i>o<n> picks a free-text option with its text, and xq<i>
    is question i's "Other…". Raises ValueError when it names nothing."""
    match = re.fullmatch(r"x?q(\d)(?:o(\d{1,2}))?", action)
    questions = questions_of(item)
    try:
        qi = int(match[1])
        question = questions[qi]
        if match[2] is None:
            if not question.get("allowOther"):
                raise IndexError
            return qi, question, None, None
        n = int(match[2])
        return qi, question, n, (question.get("options") or [])[n]
    except (TypeError, IndexError):
        raise ValueError("That option isn't on this question any more.") from None


def form_picks(item, picks, texts):
    """[(question number, labels picked, text)] for each question of a form
    with something picked, in order."""
    out = []
    for qi, question in enumerate(questions_of(item)):
        labels = {o.get("id"): line(o.get("label"), 80) for o in question.get("options") or []}
        ids = [i for i in (picks.get(question.get("id")) or []) if i in labels]
        text = (texts.get(question.get("id")) or "").strip()
        if ids or text:
            out.append((qi + 1, [labels[i] for i in ids], text))
    return out


def picks_line(picked):
    return "; ".join(f"{n}. " + ", ".join(labels + ([line(text, 100)] if text else [])) for n, labels, text in picked)


def approval_lines(kind, payload):
    def get(*keys):
        for key in keys:
            value = payload.get(key)
            if value not in (None, "", [], {}):
                return value if isinstance(value, str) else json.dumps(value)
        return None

    lines = []
    if kind == "hire_agent":
        lines.append(f"Hire {get('name') or 'an agent'}" + (f" as {get('role')}" if get("role") else ""))
        for label, key in (("Title", "title"), ("Can", "capabilities"), ("Runs on", "adapterType")):
            if get(key):
                lines.append(f"{label}: {get(key)}")
    elif kind == "approve_ceo_strategy":
        lines += [v for v in (get("title"), get("plan", "description", "strategy", "text")) if v]
    elif kind == "budget_override_required":
        def cents(key):
            value = payload.get(key)
            return f"${value / 100:,.2f}" if isinstance(value, (int, float)) else "?"
        lines.append(f"{get('scopeName', 'scopeType') or 'A'} budget, {get('metric') or 'spend'}"
                     + (f" per {get('windowKind')}" if get("windowKind") else "")
                     + f": limit {cents('budgetAmount')}, observed {cents('observedAmount')}")
        if get("guidance"):
            lines.append(get("guidance"))
    else:
        lines += [v for v in (get("title"), get("summary")) if v]
        if get("recommendedAction"):
            lines.append(f"Recommended: {get('recommendedAction')}")
        if get("nextActionOnApproval"):
            lines.append(f"If you approve: {get('nextActionOnApproval')}")
        risks = payload.get("risks")
        if isinstance(risks, list) and risks:
            lines.append("Risks:")
            for risk in risks[:8]:
                text = risk if isinstance(risk, str) else (risk.get("title") or risk.get("description") or json.dumps(risk)) \
                    if isinstance(risk, dict) else json.dumps(risk)
                lines.append(f"- {line(text, 300)}")
    return [trim(v, 1500) for v in lines] or ["(nothing in its payload to show)"]


def body_of(item, brief=False):
    """The card's text. brief leaves out help text and option descriptions,
    for a card that doesn't fit a channel's limit whole."""
    payload = item.get("payload") or {}
    who = item.get("agent") or "An agent"
    if item["type"] == "approval":
        lines = [f"Approval · {who} asks: {APPROVAL_TYPES.get(item['kind'], item['kind'])}", ""]
        lines += approval_lines(item["kind"], payload)
        return "\n".join(lines)

    issue = item["issue"]["identifier"]
    lines = []
    kind = item["kind"]
    if kind == "ask_user_questions":
        lines.append(f"{issue} · {who} asks")
        title = item.get("title") or payload.get("title")
        questions = payload.get("questions") or []
        if title and (not questions or line(title, 999) != line(questions[0].get("prompt"), 999)):
            lines.append(trim(title, 300))
        several = len(questions) > 1
        shown = questions if supported(item) else questions[:3]
        for qi, question in enumerate(shown, 1):
            prompt = trim(question.get("prompt"), 300 if brief else 1000)
            lines += ["", f"{qi}) {prompt}" if several else prompt]
            if question.get("helpText") and not brief:
                lines.append(trim(question["helpText"], 500))
            if question.get("selectionMode") == "multi":
                lines.append("(Pick any.)")
            elif several:
                lines.append("(Pick one.)")
            for n, option in enumerate((question.get("options") or [])[:MAX_OPTIONS], 1):
                lines.append(f"{f'{qi}.{n}' if several else f'{n}.'} {line(option.get('label'), 300)}"
                             + (f": {line(option.get('description'), 400)}" if option.get("description") and not brief else ""))
            if question.get("allowOther") and several:
                lines.append(f"{qi}. Other: your own answer")
        if len(questions) > len(shown):
            lines.append(f"…and {len(questions) - len(shown)} more questions.")
        if several and supported(item):
            lines += ["", "Pick an answer for each, then Submit. Nothing is sent until then."]
    elif kind in ("request_confirmation", "request_checkbox_confirmation"):
        lines += [f"{issue} · {who} asks you to confirm", "", trim(payload.get("prompt"), 1000)]
        if kind == "request_checkbox_confirmation":
            for n, option in enumerate((payload.get("options") or [])[:MAX_OPTIONS], 1):
                lines.append(f"{n}. {line(option.get('label'), 300)}"
                             + (f": {line(option.get('description'), 400)}" if option.get("description") else ""))
        if payload.get("detailsMarkdown"):
            lines += ["", trim(payload["detailsMarkdown"], 300 if brief else 1500)]
    else:
        lines += [f"{issue} · {who} asks", "", line(item.get("title") or kind.replace("_", " "), 300)]
    if item.get("summary"):
        lines += ["", trim(item["summary"], 200 if brief else 600)]
    if not supported(item):
        lines += ["", "Answer this one in Paperclip."]
    return "\n".join(lines)


def buttons_of(item, selected, picks=None, texts=None):
    """Rows of (label, action). Actions: o<n> picks option n, t<n> toggles
    it, s submits the picks, ok accepts or approves, no rejects, and those
    starting with x ask for text first: xo<n> for a free-text option, xa
    for "Other", xno to reject with a reason. A form's are in form_question:
    q<i>o<n> marks a pick, xq<i>o<n> and xq<i> take text, and s sends them."""
    if not supported(item):
        return []
    payload = item["payload"]
    if item["type"] == "approval":
        return [[("Approve", "ok"), ("Reject", "no"), ("Reject with a note…", "xno")]]
    if form(item):
        picks, texts = picks or {}, texts or {}
        rows = []
        for qi, question in enumerate(questions_of(item)):
            picked = picks.get(question["id"]) or []
            several = question.get("selectionMode") == "multi"
            row = []
            for n, option in enumerate(question.get("options") or []):
                on = option.get("id") in picked
                mark = ("☑ " if on else "☐ ") if several else ("● " if on else "○ ")
                label = f"{mark}{qi + 1}.{n + 1} {line(option.get('label'), 50)}"
                row.append((label + ("…" if option.get("freeText") else ""),
                            f"xq{qi}o{n}" if option.get("freeText") else f"q{qi}o{n}"))
            if question.get("allowOther"):
                row.append((("✎ " if texts.get(question["id"]) else "") + f"{qi + 1}. Other…", f"xq{qi}"))
            rows.append(row)
        rows.append([(line(payload.get("submitLabel") or "Submit", 40), "s")])
        return rows

    rows = []
    options = options_of(item)
    for n, option in enumerate(options):
        label = f"{n + 1}. {line(option.get('label'), 60)}"
        if option.get("freeText"):
            rows.append((label + "…", f"xo{n}"))
        elif multi(item):
            rows.append((("☑ " if option.get("id") in selected else "☐ ") + label, f"t{n}"))
        else:
            rows.append((label, f"o{n}"))
    # One option a row while they fit, then five a row, so even MAX_OPTIONS
    # options take four rows, and the controls a fifth.
    per_row = 1 if len(rows) <= 4 else 5
    rows = [rows[i: i + per_row] for i in range(0, len(rows), per_row)]

    controls = []
    if item["kind"] == "ask_user_questions":
        question = payload["questions"][0]
        if multi(item):
            controls.append((line(payload.get("submitLabel") or "Submit", 40), "s"))
        if question.get("allowOther"):
            controls.append(("Other…", "xa"))
    else:
        controls.append((line(payload.get("acceptLabel") or "Accept", 40), "ok"))
        reject = line(payload.get("rejectLabel") or "Reject", 40)
        if payload.get("rejectRequiresReason"):
            controls.append((reject + "…", "xno"))
        else:
            controls.append((reject, "no"))
            if payload.get("allowDeclineReason", True):
                controls.append(("Reject with a reason…", "xno"))
    if controls:
        rows.append(controls)
    return rows


def link_of(item, link):
    if not link:
        return None
    if item["type"] == "approval":
        return f"{link}/approvals/{item['id']}"
    return f"{link}/issues/{item['issue']['identifier']}"


def answer_of(item, action, text, selected, picks=None, texts=None):
    """The call that answers item for a press, and what it says in a word.
    Raises ValueError with what to tell Justin when the press can't go."""
    payload = item["payload"]
    if form(item):
        if action != "s":
            raise ValueError("That button doesn't fit this question.")
        picks, texts = picks or {}, texts or {}
        answers = []
        for qi, question in enumerate(questions_of(item)):
            known = {o.get("id") for o in question.get("options") or []}
            ids = [i for i in (picks.get(question["id"]) or []) if i in known]
            other = (texts.get(question["id"]) or "").strip()
            if not ids and not other:
                if question.get("required", True):
                    raise ValueError(f"Answer question {qi + 1} first.")
                continue
            answers.append({"questionId": question["id"], "optionIds": ids, **({"otherText": other} if other else {})})
        return "POST", f"/api/issues/{item['issue']['id']}/interactions/{item['id']}/respond", {"answers": answers}, \
            picks_line(form_picks(item, picks, texts))
    if item["type"] == "approval":
        base = f"/api/approvals/{item['id']}"
        if action == "ok":
            return "POST", f"{base}/approve", {}, "Approved"
        if action == "no":
            return "POST", f"{base}/reject", {}, "Rejected"
        if action == "xno":
            return "POST", f"{base}/reject", {"decisionNote": text}, f"Rejected: {line(text, 200)}"
        raise ValueError("That button doesn't fit this approval.")

    base = f"/api/issues/{item['issue']['id']}/interactions/{item['id']}"
    options = options_of(item)
    labels = {option.get("id"): line(option.get("label"), 80) for option in options}

    def option(n):
        try:
            return options[int(n)]
        except (ValueError, IndexError):
            raise ValueError("That option isn't on this question any more.") from None

    if item["kind"] == "ask_user_questions":
        question = payload["questions"][0]
        picked = [i for i in selected if i in labels] if multi(item) else []
        if action.startswith("o"):
            chosen = option(action[1:])
            return "POST", f"{base}/respond", {"answers": [{"questionId": question["id"], "optionIds": [chosen["id"]]}]}, labels[chosen["id"]]
        if action.startswith("xo"):
            chosen = option(action[2:])
            ids = picked + [chosen["id"]] if chosen["id"] not in picked else picked
            what = ", ".join(labels[i] for i in ids) + f": {line(text, 200)}"
            return "POST", f"{base}/respond", {"answers": [{"questionId": question["id"], "optionIds": ids, "otherText": text}]}, what
        if action == "xa":
            what = ", ".join([labels[i] for i in picked] + [line(text, 200)])
            return "POST", f"{base}/respond", {"answers": [{"questionId": question["id"], "optionIds": picked, "otherText": text}]}, what
        if action == "s":
            if not picked and question.get("required", True):
                raise ValueError("Pick at least one first.")
            what = ", ".join(labels[i] for i in picked) or "nothing"
            return "POST", f"{base}/respond", {"answers": [{"questionId": question["id"], "optionIds": picked}]}, what
        raise ValueError("That button doesn't fit this question.")

    if action == "ok":
        if item["kind"] == "request_checkbox_confirmation":
            picked = [i for i in selected if i in labels]
            least, most = payload.get("minSelected") or 0, payload.get("maxSelected")
            if len(picked) < least:
                raise ValueError(f"Pick at least {least} first.")
            if most is not None and len(picked) > most:
                raise ValueError(f"Pick at most {most}.")
            what = "Accepted" + (": " + ", ".join(labels[i] for i in picked) if picked else "")
            return "POST", f"{base}/accept", {"selectedOptionIds": picked}, what
        return "POST", f"{base}/accept", {}, "Accepted"
    if action == "no":
        if payload.get("rejectRequiresReason"):
            raise ValueError("This one needs a reason.")
        return "POST", f"{base}/reject", {}, "Rejected"
    if action == "xno":
        return "POST", f"{base}/reject", {"reason": text}, f"Rejected: {line(text, 200)}"
    raise ValueError("That button doesn't fit this confirmation.")


def text_prompt(item, action):
    """(title, label) for asking Justin to type, in a Telegram reply
    prompt."""
    where = item["issue"]["identifier"] if item["type"] == "interaction" else "Approval"
    if action == "xno":
        label = (item["payload"].get("rejectReasonLabel") if item["type"] == "interaction" else None) or "Why you're rejecting it"
        return f"{where}: reject", label
    if action.startswith("xq"):
        try:
            qi, question, _, option = form_question(item, action)
        except ValueError:
            return f"{where}: your answer", "Other"
        return f"{where}: question {qi + 1}", line(option.get("label") if option else question.get("prompt"), 80)
    if action.startswith("xo"):
        options = options_of(item)
        try:
            return f"{where}: your answer", line(options[int(action[2:])].get("label"), 80)
        except (ValueError, IndexError):
            pass
    return f"{where}: your answer", "Other"


def outcome_of(item, current):
    """{"via": "Paperclip" or None, "what": ...} for an item that's no
    longer pending, from what Paperclip says of it now (None if it's gone)."""
    if current is None:
        return {"via": None, "what": "it's gone from Paperclip"}
    status = current.get("status") or "?"
    if item["type"] == "approval":
        note = current.get("decisionNote")
        what = status.replace("_", " ").capitalize() + (f": {line(note, 200)}" if note else "")
        return {"via": "Paperclip" if status in ANSWERED else None, "what": what}
    result = current.get("result") or {}
    if status == "pending":
        return {"via": None, "what": "its issue was closed"}
    if status == "answered":
        # Option ids are only unique within a question.
        questions = (current.get("payload") or item["payload"]).get("questions") or []
        by_id = {q.get("id"): (n, q) for n, q in enumerate(questions, 1)}
        parts = []
        for answer in result.get("answers") or []:
            n, question = by_id.get(answer.get("questionId"), (None, {}))
            labels = {o.get("id"): line(o.get("label"), 80) for o in question.get("options") or []}
            said = [labels.get(i, i) for i in answer.get("optionIds") or []]
            if answer.get("otherText"):
                said.append(line(answer["otherText"], 200 if len(questions) < 2 else 100))
            if said:
                parts.append((f"{n}. " if len(questions) > 1 and n else "") + ", ".join(said))
        return {"via": "Paperclip", "what": ("; " if len(questions) > 1 else ", ").join(parts) or "answered"}
    if status in ("accepted", "rejected"):
        labels = {o.get("id"): line(o.get("label"), 80) for o in options_of(item)}
        picked = [labels.get(i, i) for i in result.get("selectedOptionIds") or []]
        reason = result.get("reason")
        what = status.capitalize() + (": " + ", ".join(picked) if picked else "") + (f": {line(reason, 200)}" if reason else "")
        return {"via": "Paperclip", "what": what}
    return {"via": None, "what": status.replace("_", " ")}


def render(entry, link):
    """The card for an entry: its text, its rows of (label, action), its
    link, and the token its buttons carry."""
    item, done = entry["item"], entry.get("done")
    picks, texts = entry.get("picks") or {}, entry.get("texts") or {}
    if done:
        status = f"✓ Answered in {done['via']}: {done['what']}" if done.get("via") else f"No longer waiting: {done['what']}."
        rows = []
    else:
        rows = buttons_of(item, entry.get("selected") or [], picks, texts)
        picked = form_picks(item, picks, texts) if form(item) else []
        status = f"So far: {picks_line(picked)}" if picked else None
    return {"token": entry["token"], "text": body_of(item), "brief": body_of(item, brief=True),
            "status": status, "rows": rows, "url": link_of(item, link)}


def card_text(card, limit):
    """The card's text within limit: whole if it fits, else without the
    descriptions, trimmed if even that doesn't."""
    status = card.get("status")
    room = limit - (len(status) + 2 if status else 0)
    text = card["text"]
    if len(text) > room and card.get("brief"):
        text = card["brief"]
    return trim(text, room) + (f"\n\n{status}" if status else "")


def needs_text(action):
    return action.startswith("x")


def waits_on_agent(issue):
    """Whether an issue is in a review or approval stage that waits on an agent, with nothing running on it."""
    state = issue.get("executionState") or {}
    participant = state.get("currentParticipant") or {}
    return (issue.get("status") == "in_review" and state.get("status") == "pending"
            and participant.get("type") == "agent" and bool(participant.get("agentId")) and not issue.get("activeRun"))


def review_key(issue):
    """One stage of one issue: a new round of review is a new status version."""
    state = issue["executionState"]
    return ":".join(str(x) for x in (issue["id"], issue.get("statusVersion"), state.get("currentStageId"),
                                     state["currentParticipant"]["agentId"]))


def when(moment):
    return datetime.datetime.fromisoformat(moment.replace("Z", "+00:00"))


def token_of(key):
    return hashlib.sha256(key.encode()).hexdigest()[:8]


# Images for a card.

def images_of(issue, interaction, comments=()):
    """The images the run that asked attached to the issue, oldest first:
    what an agent shows Justin for a pick, like design mockups. They're the
    issue's work products, or images in that run's comments, which is how
    Claude Code showed LAB-226's."""
    run = interaction.get("sourceRunId")
    found = []
    for comment in comments if run else ():
        if run not in (comment.get("createdByRunId"), comment.get("derivedCreatedByRunId")):
            continue
        shown = re.findall(rf"!\[([^\]]*)\]\(/api/attachments/({ID})/content\)", comment.get("body") or "")
        for n, (alt, attachment) in enumerate(shown):
            found.append({"id": attachment, "type": None, "size": None, "name": None,
                          "created": f"{comment.get('createdAt') or ''}#{n:03d}", "title": line(alt, 200)})
    for product in (issue or {}).get("workProducts") or []:
        meta = product.get("metadata") or {}
        if (run and product.get("type") == "artifact" and product.get("createdByRunId") == run
                and meta.get("contentType") in MEDIA_TYPES and re.fullmatch(ID, str(meta.get("attachmentId")))):
            found.append({"id": meta["attachmentId"], "type": meta["contentType"], "size": meta.get("byteSize"),
                          "name": meta.get("originalFilename"), "created": product.get("createdAt") or "",
                          "title": line(product.get("title") or meta.get("originalFilename") or "", 200)})
    seen = set()
    found = [image for image in sorted(found, key=lambda image: image["created"])
             if not (image["id"] in seen or seen.add(image["id"]))]
    return found[:ALBUM]


def upload_name(image, n):
    """A file name safe in a multipart header."""
    name = re.sub(r"[^A-Za-z0-9._-]", "_", str(image.get("name") or ""))[:80]
    return name or f"image-{n + 1}.{image['type'].split('/')[1]}"


def form_data(fields, files, boundary):
    """multipart/form-data for an upload: each field as text, JSON when it
    isn't a string, and files as (name, bytes, type)."""
    out = bytearray()
    for name, value in fields.items():
        out += f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n'.encode()
        out += (value if isinstance(value, str) else json.dumps(value)).encode() + b"\r\n"
    for name, (filename, data, kind) in files.items():
        out += (f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"; filename="{filename}"\r\n'
                f"Content-Type: {kind}\r\n\r\n").encode() + data + b"\r\n"
    out += f"--{boundary}--\r\n".encode()
    return bytes(out)


# An issue's status message.

def pull_request(issue):
    """The issue's pull request from its work products, as {"number",
    "url", "status"}, or None."""
    found = [w for w in (issue or {}).get("workProducts") or [] if w.get("type") == "pull_request" and w.get("url")]
    if not found:
        return None
    product = next((w for w in found if w.get("isPrimary")), found[0])
    number = re.search(r"/pull/(\d+)", product["url"])
    return {"number": number[1] if number else None, "url": product["url"], "status": product.get("status")}


def pr_name(pr):
    return f"PR {pr['number']}" if pr["number"] else "its PR"


def stage_phrase(kind, name):
    if kind == "approval":
        return f"approval by {name}"
    if name == "you":
        return "your review"
    return f"{'design' if name == DESIGNER else 'code'} review by {name}"


def stages_of(issue, agents):
    """[(stage id, what it is)] for the issue's review and approval stages,
    in order."""
    out = []
    for stage in (issue.get("executionPolicy") or {}).get("stages") or []:
        names = ["you" if p.get("type") == "user" else agents.get(p.get("agentId")) or "an agent"
                 for p in stage.get("participants") or []]
        out.append((stage.get("id"), stage_phrase(stage.get("type"), " or ".join(names) or "nobody")))
    return out


def asks_what(interaction):
    payload = interaction.get("payload") or {}
    questions = payload.get("questions") or []
    return (interaction.get("title") or payload.get("title") or (questions[0].get("prompt") if questions else None)
            or payload.get("prompt") or (interaction.get("kind") or "a question").replace("_", " "))


SMOKE = "Smoke test "


def put_away(issue):
    """Archived or hidden in Paperclip. Only the issue itself says so; the
    issue list leaves it out."""
    return bool(issue.get("archivedAt") or issue.get("hiddenAt"))


def kept(issue):
    """Not put away, not one of smoke-e2e's, which it files as the board too
    and leaves open as a record, and not an eval run, whose message would
    name its agent."""
    return not put_away(issue) and not (issue.get("title") or "").startswith(SMOKE) \
        and not (issue.get("kvLabels") or {}).get("eval")


def followed(issue):
    """Whether an issue gets a status message for its own sake: one a person
    filed. One an agent filed under it follows from that (see read)."""
    return bool(issue.get("createdByUserId")) and kept(issue)


def phase_of(issue, asks, hold, agents):
    """Where an issue a person filed stands, as {"key", "now", "next",
    "timed"}. asks are its cards for the board, hold what the bridge made of
    a hold on it. key changes when the phase does, and a timed phase says
    since when."""
    if issue is None:
        return {"key": "gone", "now": "Gone from Paperclip", "next": "nothing"}
    status = issue.get("status")
    pr = pull_request(issue)
    landing = pr and pr.get("status") not in LANDED
    finish = f"it's ready for you to land {pr_name(pr)}" if landing else "it's done"
    run = issue.get("activeRun") or {}
    agent = run.get("agentId") or issue.get("assigneeAgentId")
    who = agents.get(agent) or ("you" if issue.get("assigneeUserId") else "nobody yet")
    stages = stages_of(issue, agents)
    if status == "done":
        return {"key": "done", "now": "Done", "next": f"you land {pr_name(pr)}" if landing else "nothing"}
    if status == "cancelled":
        return {"key": "cancelled", "now": "Cancelled", "next": "nothing"}
    if asks:
        asker = agents.get(asks[0].get("createdByAgentId")) or who
        if hold and hold["verdict"] == "needs":
            then = f"answer it, then Paperclip's hold needs you: {hold['why']}"
        elif hold and hold["verdict"] != "settling":
            then = f"board-bridge clears Paperclip's hold and {asker} carries on once you answer"
        else:
            then = f"{asker} carries on once you answer"
        return {"key": f"asks:{asks[0]['id']}", "now": f"Waiting on you: {line(asks_what(asks[0]), 150)}", "next": then}
    if hold:
        if hold["verdict"] == "cleared":
            return {"key": "held:cleared", "now": "Held by Paperclip after a run it stopped; board-bridge cleared it",
                    "next": f"{who} carries on"}
        if hold["verdict"] == "waiting":
            return {"key": "held:waiting", "now": "Held by Paperclip after a run it stopped",
                    "next": f"board-bridge clears it once {hold['why']}"}
        if hold["verdict"] == "settling":
            return {"key": "held:settling", "now": "Held by Paperclip, seeing if it lifts it itself",
                    "next": f"it needs you if it's still held at {when(hold['why']):%H:%M} UTC"}
        return {"key": "held:needs", "now": "Held by Paperclip", "next": f"needs you: {hold['why']}"}
    state = issue.get("executionState") or {}
    participant = state.get("currentParticipant") or {}
    if status == "in_review" and state.get("status") == "pending" and participant:
        ids = [stage for stage, _ in stages]
        rest = [phrase for _, phrase in stages[ids.index(state["currentStageId"]) + 1:]] \
            if state.get("currentStageId") in ids else []
        after = ", then ".join(rest + [finish])
        if participant.get("type") == "user":
            mine = "your approval" if state.get("currentStageType") == "approval" else "your review"
            return {"key": f"review:{state.get('currentStageId')}:you", "now": f"Waiting on you: {mine}", "next": after}
        name = agents.get(participant.get("agentId")) or "an agent"
        return {"key": f"review:{state.get('currentStageId')}:{participant.get('agentId')}",
                "now": f"In {stage_phrase(state.get('currentStageType'), name)}", "timed": True, "next": after}
    if status == "blocked":
        descriptor = issue.get("unblockDescriptor") or {}
        action = line(descriptor.get("action"), 150)
        if descriptor.get("owner") == "board":
            return {"key": "blocked:you", "now": f"Waiting on you: {action or 'it is blocked on you'}",
                    "next": f"{who} carries on once that's done"}
        waits = [b.get("identifier") for b in issue.get("blockedBy") or []
                 if b.get("identifier") and b.get("status") not in ("done", "cancelled")]
        if waits and not action:
            return {"key": f"blocked:{','.join(waits)}", "now": f"Waiting on {', '.join(waits)}",
                    "next": f"{' and '.join(waits)} {'has its' if len(waits) == 1 else 'have their'} own "
                            f"message; {who} carries on once {'it is' if len(waits) == 1 else 'they are'} done"}
        return {"key": "blocked", "now": "Blocked" + (f": {action}" if action else ""),
                "next": f"{who} carries on once it's unblocked"}
    if status == "backlog":
        return {"key": "backlog", "now": "In the backlog", "next": "it waits until it's moved to todo"}
    if issue.get("workMode") == "planning":
        return {"key": f"planning:{agent}", "now": f"Planning: {who}", "timed": True,
                "next": "you confirm the plan, then it's built"}
    if status == "in_review":
        return {"key": "in_review", "now": "In review", "next": finish}
    after = ", then ".join([phrase for _, phrase in stages] + [finish]) if stages else f"{finish} once {who} finishes"
    if who == COORDINATOR:
        return {"key": f"coordinator:{'run' if run else 'queued'}", "now": f"With the {who}", "timed": True,
                "next": "it hands the work to an agent, or wraps it up once that's done"}
    if status == "todo" and not run:
        return {"key": f"queued:{agent}", "now": f"Waiting for {who} to start", "timed": True, "next": after}
    return {"key": f"building:{agent}", "now": f"Building: {who}", "timed": True, "next": after}


def pings_of(issue, asks, hold):
    """The new messages, which buzz, as (kind, text): only when Justin is
    needed and no card covers it."""
    if issue is None:
        return []
    name = issue.get("identifier")
    pr = pull_request(issue)
    if issue.get("status") == "done" and pr and pr.get("status") not in LANDED:
        return [("ready", f"{name} is ready to land: {pr_name(pr)} {pr['url']}")]
    if issue.get("status") != "cancelled" and hold and hold["verdict"] == "needs" and not asks:
        return [(f"held:{hold['action']}", f"{name} is held and needs you: {hold['why']}.")]
    return []


def clock(moment, at):
    moment = when(moment)
    return f"{moment:%H:%M} UTC" if moment.date() == at.date() else f"{moment:%b} {moment.day} {moment:%H:%M} UTC"


def status_text(entry, issue, phase, at):
    lines = [f"{entry['identifier']} · {line(entry.get('title'), 200)}",
             f"Now: {phase['now']}" + (f", since {clock(entry['since'], at)}" if phase.get("timed") else ""),
             f"Next: {phase['next']}"]
    pr = pull_request(issue)
    if pr:
        lines.append(f"{pr_name(pr).replace('its PR', 'PR')}: {pr['url']}")
    if entry.get("cleared"):
        lines.append(f"Paperclip held it after a run it stopped; board-bridge cleared that at {clock(entry['cleared'], at)}.")
    return "\n".join(lines)


class Bridge:
    def __init__(self, paperclip, state_dir, link=None, prefix="LAB", poll=20, retry=20,
                 grace=REVIEW_GRACE, rewake=REWAKE, hold_grace=HOLD_GRACE):
        self.paperclip = paperclip
        self.grace = datetime.timedelta(seconds=grace)
        self.hold_grace = datetime.timedelta(seconds=hold_grace)
        self.rewake = datetime.timedelta(seconds=rewake)
        # Issues whose review waits on an agent, from the last read, and when
        # the next of them is due a wake.
        self.stalled = []
        self.due = None
        # From the last read: the issues Paperclip holds, with what's waiting on
        # each, and the issues a person filed, with their cards for the board.
        # verdicts is what clear_holds made of each hold, by issue.
        self.held = []
        self.tracked = {}
        self.verdicts = {}
        self.agents = {}
        self.dir = pathlib.Path(state_dir)
        self.link = link
        self.prefix = prefix
        self.poll = poll
        self.retry = retry
        self.channels = []
        self.lock = asyncio.Lock()
        # Set by a nudge; a nudge during a pass makes one more pass.
        self.wake = asyncio.Event()
        self.company = None
        try:
            self.state = json.loads((self.dir / "state.json").read_text())
        except FileNotFoundError:
            self.state = {}
        except ValueError:
            log.warning("state.json can't be read, so what's waiting will be sent again")
            self.state = {}
        self.state.setdefault("items", {})
        self.state.setdefault("reviews", {})
        self.state.setdefault("issues", {})
        self.state.setdefault("holds", {})
        # How often each reviewer's stopped run has been cleared, by run id.
        self.state.setdefault("review_clears", {})
        try:
            self.status = json.loads((self.dir / "status.json").read_text())
        except (FileNotFoundError, ValueError):
            self.status = {}
        self.status["started"] = iso(now())
        self.status.setdefault("answered", {})
        self.status.setdefault("recent", [])
        self.status.setdefault("cleared", [])
        self.errors = []

    # State and status.

    def save(self):
        write_json(self.dir / "state.json", self.state)

    def save_status(self):
        self.status["channels"] = [c.name for c in self.channels]
        self.status["waiting"] = [
            {"key": key, "issue": (e["item"].get("issue") or {}).get("identifier"), "kind": e["item"]["kind"],
             "sent": sorted(e.get("sent") or {}), "created": e["item"].get("created"),
             "sent_at": e.get("sent_at") or {}, "answered": e.get("done")}
            for key, e in sorted(self.state["items"].items())]
        self.status["issues"] = [
            {"issue": e.get("identifier"), "phase": e.get("phase"), "since": e.get("since"),
             "sent": sorted(e.get("ref") or {}), "pinged": e.get("pinged") or []}
            for _, e in sorted(self.state["issues"].items())]
        # agent-watch reads it as another user.
        write_json(self.dir / "status.json", self.status, 0o644)

    def problem(self, text):
        log.warning("%s", text)
        self.errors.append(text)

    def entry(self, token):
        return next(((k, e) for k, e in self.state["items"].items() if e["token"] == token), (None, None))

    def card(self, entry):
        return render(entry, self.link)

    # Reading Paperclip.

    def read(self):
        """Every pending item, by key. On the way it keeps what the rest of
        the pass needs: reviews Paperclip forgot, issues Paperclip holds, and
        the issues a person filed."""
        call = self.paperclip.call
        if self.company is None:
            company = next((c for c in call("GET", "/api/companies") or [] if c.get("issuePrefix") == self.prefix), None)
            if company is None:
                raise Failure(f"the board key sees no company with the prefix {self.prefix}")
            self.company = company["id"]
        base = f"/api/companies/{self.company}"
        agents = self.agents = {a["id"]: a.get("name") for a in call("GET", f"{base}/agents") or []}
        items = {}
        stalled, held, tracked = [], [], {}
        rows, children = {}, {}
        for issue in call("GET", f"{base}/issues?status={OPEN_ISSUE}&limit=1000") or []:
            interactions = call("GET", f"/api/issues/{issue['id']}/interactions") or []
            pending = [i for i in interactions if i.get("status") == "pending"]
            asks = sorted((i for i in pending if not i.get("addresseeAgentId")), key=lambda i: i.get("createdAt") or "")
            idle_review = issue.get("status") == "in_review" and not pending
            # The issue list leaves out the execution state, the hold and the work
            # products; the issue itself has them, but not the run going, which
            # the list has.
            full = None
            # Where a hold can sit: blocked or todo with nothing running, or with a
            # recovery action. The list doesn't say; the issue does.
            holdable = issue.get("status") in ("blocked", "todo") and not issue.get("activeRun")
            if issue.get("createdByUserId") or asks or issue.get("activeRecoveryAction") or idle_review or holdable:
                full = {**issue, **(call("GET", f"/api/issues/{issue['id']}") or {})}
            if idle_review and waits_on_agent(full):
                stalled.append(full)
            if full and full.get("executionBlocker") and not put_away(full):
                held.append((full, pending))
            if full and followed(full):
                tracked[issue["id"]] = (full, asks)
            rows[issue["id"]] = (issue, full, asks, pending)
            if issue.get("parentId"):
                children.setdefault(issue["parentId"], []).append(issue["id"])
            comments = None
            for i in asks:
                key = f"i:{i['id']}"
                known = self.state["items"].get(key)
                if known is not None:
                    images = known["item"].get("images")
                else:
                    if comments is None and i.get("sourceRunId"):
                        comments = call("GET", f"/api/issues/{issue['id']}/comments?order=desc&limit=100") or []
                    images = images_of(full, i, comments or ())
                item = items[key] = {
                    "type": "interaction", "kind": i.get("kind"), "id": i["id"], "created": i.get("createdAt") or "",
                    "issue": {"id": issue["id"], "identifier": issue.get("identifier"), "title": issue.get("title")},
                    "agent": agents.get(i.get("createdByAgentId")) or agents.get(issue.get("assigneeAgentId")),
                    "title": i.get("title"), "summary": i.get("summary"), "payload": i.get("payload") or {}}
                if images:
                    item["images"] = images
        # An agent's issue under a followed one is followed too: the
        # coordinator hands the work to a writer that way.
        under = list(tracked)
        while under:
            for child in children.pop(under.pop(), []):
                issue, full, asks, pending = rows[child]
                if child in tracked:
                    continue
                if full is None:
                    full = {**issue, **(call("GET", f"/api/issues/{child}") or {})}
                    if full.get("executionBlocker") and not put_away(full):
                        held.append((full, pending))
                if kept(full):
                    tracked[child] = (full, asks)
                    under.append(child)
        # A status message whose issue isn't open any more gets its last word.
        for issue_id in [k for k in list(self.state["issues"]) if k not in tracked]:
            try:
                issue = call("GET", f"/api/issues/{issue_id}")
            except Failure as err:
                if "HTTP 404" not in str(err):
                    raise
                issue = None
            if issue is not None and not kept(issue):
                # Put away since: it's dropped, and its message left as it was.
                del self.state["issues"][issue_id]
                continue
            tracked[issue_id] = (issue, [])
        for a in call("GET", f"{base}/approvals?status=pending") or []:
            items[f"a:{a['id']}"] = {
                "type": "approval", "kind": a.get("type"), "id": a["id"], "created": a.get("createdAt") or "",
                "agent": agents.get(a.get("requestedByAgentId")), "payload": a.get("payload") or {}}
        self.stalled, self.held, self.tracked = stalled, held, tracked
        return items

    def rouse(self):
        """Wake each stalled review's agent that Paperclip didn't (see the top)."""
        seen = self.state["reviews"]
        live = {review_key(issue): issue for issue in self.stalled}
        for key in [k for k in seen if k not in live]:
            del seen[key]
        at = now()
        due = []
        for key, issue in live.items():
            entry = seen.setdefault(key, {"issue": issue.get("identifier"), "seen": iso(at)})
            if entry.get("woken") or at - when(entry["seen"]) < self.grace:
                continue
            if entry.get("tried") and at - when(entry["tried"]) < self.rewake:
                continue
            due.append((issue, entry))
        if due:
            self.wake_due(due)
        waiting = [when(e["tried"]) + self.rewake if e.get("tried") else when(e["seen"]) + self.grace
                   for e in seen.values() if not e.get("woken")]
        self.due = min(waiting, default=None)

    def wake_due(self, due):
        at = now()
        runs = self.paperclip.call("GET", f"/api/companies/{self.company}/heartbeat-runs?limit=200") or []
        for issue, entry in due:
            state = issue["executionState"]
            agent = state["currentParticipant"]["agentId"]
            name = self.agents.get(agent) or "its agent"
            on_it = [r for r in runs if r.get("issueId") == issue["id"] and r.get("createdAt")]
            writer = (state.get("returnAssignee") or {}).get("agentId")
            began = max((when(r["createdAt"]) for r in on_it if r.get("agentId") == writer),
                        default=when(entry["seen"]) - datetime.timedelta(seconds=60))
            if any(r.get("agentId") == agent and when(r["createdAt"]) > began for r in on_it):
                # Paperclip woke it after all; the stage is its business now.
                entry["woken"] = "by Paperclip"
                continue
            stage = state.get("currentStageType") or "review"
            entry["tried"] = iso(at)
            entry["tries"] = entry.get("tries", 0) + 1
            answer = self.paperclip.call("POST", f"/api/agents/{agent}/wakeup", {
                "source": "assignment", "triggerDetail": "system",
                "reason": "execution_approval_requested" if stage == "approval" else "execution_review_requested",
                "payload": {"issueId": issue["id"], "mutation": "update"}}) or {}
            if answer.get("status") == "skipped":
                log.info("Paperclip skipped waking %s for %s's %s again (%s); trying again later", name,
                         issue.get("identifier"), stage, line(answer.get("message") or answer.get("reason") or "", 200))
                continue
            entry["woken"] = iso(at)
            log.info("woke %s for %s's %s, which Paperclip hadn't", name, issue.get("identifier"), stage)
            self.status["woken"] = ([{"issue": issue.get("identifier"), "agent": name, "stage": stage,
                                      "tries": entry["tries"], "at": iso(at)}] + self.status.get("woken", []))[:20]

    def current(self, item):
        """What Paperclip says of an item now, or None if it's gone."""
        if item["type"] == "approval":
            try:
                return self.paperclip.call("GET", f"/api/approvals/{item['id']}")
            except Failure as err:
                if "HTTP 404" in str(err):
                    return None
                raise
        try:
            listed = self.paperclip.call("GET", f"/api/issues/{item['issue']['id']}/interactions") or []
        except Failure as err:
            if "HTTP 404" in str(err):
                return None
            raise
        return next((i for i in listed if i.get("id") == item["id"]), None)

    # Paperclip's holds.

    def judge_hold(self, issue, pending, memory):
        """What to do with a hold on an issue (see the top), as (verdict,
        why, facts): "clear" with the facts for the evidence, "waiting"
        until why, "needs" Justin because why, or "cleared" already."""
        blocker = issue["executionBlocker"]
        # Paperclip doesn't always show the hold's recovery action as active
        # (LAB-226's was settled as "no replay"). The board may still resolve
        # it by the hold's own id, which reopens it, and Paperclip refuses that
        # if it isn't the board's.
        action = issue.get("activeRecoveryAction") or {"id": blocker.get("recoveryActionId"), "ownerType": "board"}
        run_id = blocker.get("runId")
        if memory.get("cleared"):
            return "cleared", "board-bridge cleared it", None
        if blocker.get("cause") != RECONCILE:
            return "needs", f"Paperclip holds it for {line(blocker.get('cause') or 'no reason it gives', 80)}", None
        if not blocker.get("recoveryActionId") or action.get("id") != blocker["recoveryActionId"] \
                or action.get("ownerType") != "board" or not run_id:
            return "needs", "its recovery action isn't one the board can clear", None
        if memory.get("tries", 0) >= CLEAR_TRIES:
            return "needs", f"clearing it failed: {memory.get('error')}", None
        if pending:
            # Clearing wakes the agent, which should wake to the answer.
            return "waiting", "the card is answered", None
        if issue.get("activeRun"):
            return "waiting", "the run going ends", None
        state = issue.get("executionState") or {}
        if state.get("status") == "pending":
            return self.judge_review_hold(issue, state, run_id, action["id"])
        call = self.paperclip.call
        run = call("GET", f"/api/heartbeat-runs/{run_id}") or {}
        if run.get("invocationSource") != "automation":
            return "needs", f"the run it stopped was started by {run.get('invocationSource') or 'someone'}, not Paperclip", None
        if run.get("issueId") != issue["id"]:
            return "needs", "the run it stopped was on another issue", None
        if not run.get("finishedAt"):
            return "waiting", "the run it stopped ends", None
        seconds = (when(run["finishedAt"]) - when(run.get("startedAt") or run["createdAt"])).total_seconds()
        if seconds >= QUICK_RUN:
            return "needs", f"the run it stopped went on for {seconds:.0f} s", None
        content = (call("GET", f"/api/heartbeat-runs/{run_id}/log") or {}).get("content") or ""
        # Output the log doesn't show is output too.
        if agent_lines(content) or (run.get("lastOutputBytes") or 0) > len(content.encode()):
            return "needs", "the run it stopped wrote a log", None
        comments = call("GET", f"/api/issues/{issue['id']}/comments?order=desc&limit=100") or []
        if any(run_id in (c.get("createdByRunId"), c.get("derivedCreatedByRunId")) for c in comments):
            return "needs", "the run it stopped left comments", None
        return "clear", None, {"run": run, "seconds": seconds, "action": action["id"], "notices": bool(content.strip())}

    def judge_review_hold(self, issue, state, run_id, action_id):
        """judge_hold for a hold on a review stage (see the top)."""
        reviewer = (state.get("currentParticipant") or {}).get("agentId")
        writer = (state.get("returnAssignee") or {}).get("agentId")
        call = self.paperclip.call
        run = call("GET", f"/api/heartbeat-runs/{run_id}") or {}
        if issue.get("status") != "in_review" or not reviewer or run.get("agentId") != reviewer:
            return "needs", "a review stage waits on it, and the run it stopped isn't the reviewer's", None
        if run.get("issueId") != issue["id"]:
            return "needs", "the run it stopped was on another issue", None
        if not run.get("finishedAt"):
            return "waiting", "the run it stopped ends", None
        if run.get("errorCode") != HANDED_ON:
            return "needs", (f"the reviewer's run it stopped ended {line(run.get('errorCode') or run.get('status'), 80)}, "
                             "not as it handed the issue on"), None
        cleared = self.state["review_clears"].get(run_id, 0)
        if cleared >= CLEAR_TRIES:
            return "needs", f"Paperclip held it again after board-bridge cleared it {cleared} times", None
        stopped = when(run["finishedAt"])
        runs = call("GET", f"/api/companies/{self.company}/heartbeat-runs?limit=200") or []
        if not writer or not any(r.get("issueId") == issue["id"] and r.get("agentId") == writer and r.get("createdAt")
                                 and when(r["createdAt"]) > stopped for r in runs):
            return "needs", "the writer hasn't run on it since the reviewer's run it stopped", None
        seconds = (stopped - when(run.get("startedAt") or run["createdAt"])).total_seconds()
        return "clear", None, {"run": run, "seconds": seconds, "action": action_id, "reviewer": reviewer,
                               "writer": writer}

    def resolve_hold(self, issue, facts):
        """Resolve the hold the way LAB-224's was by hand: restored, back to
        todo, the run stopped and nothing done. Returns the evidence."""
        if facts.get("reviewer"):
            return self.resolve_review_hold(issue, facts)
        run = facts["run"]
        evidence = (f"board-bridge checked run {run['id']}: Paperclip started it itself ({run['invocationSource']}), "
                    f"it ran {facts['seconds']:.1f} s and ended {run.get('status') or 'stopped'}"
                    + (f" ({line(run['errorCode'], 80)})" if run.get("errorCode") else "")
                    + (", its log has only Paperclip's own notices" if facts.get("notices") else ", its log is empty")
                    + f", and it left no comments on {issue.get('identifier')}. "
                    "It did nothing, so there's nothing to reconcile.")
        self.paperclip.call("POST", f"/api/issues/{issue['id']}/recovery-actions/resolve", {
            "actionId": facts["action"], "outcome": "restored", "sourceIssueStatus": "todo",
            "executionReconciliation": {"runId": run["id"], "providerStopped": True, "actionOutcome": "not_performed",
                                        "outcomeEvidence": evidence},
            "resolutionNote": "Cleared by board-bridge: the run Paperclip stopped did nothing, so the work carries on."})
        return evidence

    def resolve_review_hold(self, issue, facts):
        """Resolve a hold on a review the way LAB-244's was by hand: restored
        and left in review, then the reviewer woken at once, before Paperclip
        holds it again. Paperclip skipping the wake counts as a failed clear."""
        run, reviewer = facts["run"], facts["reviewer"]
        name = self.agents.get(reviewer) or "the reviewer"
        note = (f"Cleared by board-bridge: Paperclip stopped {name}'s run {run['id']} as its verdict handed "
                f"{issue.get('identifier')} to {self.agents.get(facts['writer']) or 'the writer'}, who has run since, "
                f"so this is a new round. Waking {name} for it.")
        self.paperclip.call("POST", f"/api/issues/{issue['id']}/recovery-actions/resolve", {
            "actionId": facts["action"], "outcome": "restored", "sourceIssueStatus": "in_review", "resolutionNote": note})
        answer = self.paperclip.call("POST", f"/api/agents/{reviewer}/wakeup", {
            "source": "assignment", "triggerDetail": "system", "reason": "execution_review_requested",
            "payload": {"issueId": issue["id"], "mutation": "update"}}) or {}
        if answer.get("status") == "skipped":
            raise Failure(f"Paperclip skipped waking {name}: {line(answer.get('message') or answer.get('reason'), 200)}")
        return note

    async def clear_holds(self):
        """Clear each hold that's safe to (see the top), and keep what was
        made of every hold for the status messages."""
        holds = self.state["holds"]
        verdicts, live, due = {}, set(), []
        for issue, pending in self.held:
            blocker = issue["executionBlocker"]
            key = blocker.get("recoveryActionId") or f"run:{blocker.get('runId')}"
            live.add(key)
            memory = holds.setdefault(key, {"issue": issue.get("identifier"), "seen": iso(now())})
            verdict = None
            try:
                verdict, why, facts = await asyncio.to_thread(self.judge_hold, issue, pending, dict(memory))
                if verdict == "clear":
                    if facts.get("reviewer"):
                        clears = self.state["review_clears"]
                        clears[facts["run"]["id"]] = clears.get(facts["run"]["id"], 0) + 1
                    await asyncio.to_thread(self.resolve_hold, issue, facts)
            except Failure as err:
                if verdict != "clear":
                    self.problem(f"Paperclip: {err}")
                    continue
                # Paperclip refused the clear; it's tried again, then left to Justin.
                memory["tries"] = memory.get("tries", 0) + 1
                memory["error"] = line(err, 200)
                log.warning("couldn't clear %s's hold (try %d): %s", issue.get("identifier"), memory["tries"], err)
                verdict, why = ("needs", f"clearing it failed: {memory['error']}") if memory["tries"] >= CLEAR_TRIES \
                    else ("waiting", "board-bridge tries again")
            else:
                if verdict == "clear":
                    at = iso(now())
                    memory["cleared"] = at
                    verdict, why = "cleared", "board-bridge cleared it"
                    if issue["id"] in self.state["issues"]:
                        self.state["issues"][issue["id"]]["cleared"] = at
                    self.status["cleared"] = ([{"issue": issue.get("identifier"), "run": facts["run"]["id"],
                                                "seconds": round(facts["seconds"], 1), "at": at}]
                                              + self.status["cleared"])[:20]
                    if facts.get("reviewer"):
                        log.info("cleared Paperclip's hold on %s's review and woke %s: its run %s was stopped as it "
                                 "handed the issue on", issue.get("identifier"),
                                 self.agents.get(facts["reviewer"]) or facts["reviewer"], facts["run"]["id"])
                    else:
                        log.info("cleared Paperclip's hold on %s: its run %s did nothing", issue.get("identifier"),
                                 facts["run"]["id"])
            if verdict == "needs":
                until = when(memory["seen"]) + self.hold_grace
                if now() < until:
                    verdict, why = "settling", iso(until)
                    due.append(until)
            verdicts[issue["id"]] = {"verdict": verdict, "why": why, "action": key}
        for key in [k for k in holds if k not in live]:
            del holds[key]
        named = {issue["executionBlocker"].get("runId") for issue, _ in self.held}
        for run_id in [r for r in self.state["review_clears"] if r not in named]:
            del self.state["review_clears"][run_id]
        self.verdicts = verdicts
        # Look again when a hold's grace is up, as for a review's wake.
        self.due = min([d for d in [self.due, *due] if d is not None], default=None)

    # Status messages.

    async def report(self):
        """One status message for each issue a person filed, edited as it
        moves on, and a new message when Justin is needed (see the top)."""
        issues = self.state["issues"]
        at = now()
        order = sorted(self.tracked.items(), key=lambda kv: (kv[1][0] or {}).get("issueNumber") or 0)
        for issue_id, (issue, asks) in order:
            entry = issues.get(issue_id)
            final = issue is None or issue.get("status") in ("done", "cancelled")
            if entry is None:
                if final:
                    continue  # done before the bridge ever saw it
                entry = issues[issue_id] = {"ref": {}, "text": {}, "pinged": []}
            if issue is not None:
                entry.update(identifier=issue.get("identifier"), title=issue.get("title"))
            hold = self.verdicts.get(issue_id)
            phase = phase_of(issue, asks, hold, self.agents)
            if entry.get("phase") != phase["key"]:
                entry.update(phase=phase["key"], since=iso(at))
            text = status_text(entry, issue, phase, at)
            url = self.link and f"{self.link}/issues/{entry['identifier']}"
            card = {"token": token_of(f"s:{issue_id}"), "text": text, "brief": None, "status": None, "rows": [],
                    "url": url, "quiet": True}
            for channel in self.channels:
                if channel.trouble() or entry["text"].get(channel.name) == text:
                    continue
                ref = entry["ref"].get(channel.name)
                try:
                    if ref is None:
                        entry["ref"][channel.name] = await channel.send(card)
                    else:
                        await channel.edit(ref, card)
                except Exception as err:  # noqa: BLE001 - a channel's trouble shouldn't stop the others
                    if "message to edit not found" in str(err):
                        # Deleted in the chat; the next pass sends a new one.
                        entry["ref"].pop(channel.name, None)
                        entry["text"].pop(channel.name, None)
                    self.problem(f"{channel.name}: couldn't update {entry['identifier']}'s status: {line(err, 200)}")
                    continue
                entry["text"][channel.name] = text
            pings = pings_of(issue, asks, hold)
            for kind, ping in pings:
                if kind in entry["pinged"]:
                    continue
                reached = False
                for channel in self.channels:
                    if channel.trouble():
                        continue
                    try:
                        await channel.send({"token": token_of(f"p:{issue_id}:{kind}"), "text": ping, "brief": None,
                                            "status": None, "rows": [], "url": url})
                        reached = True
                    except Exception as err:  # noqa: BLE001
                        self.problem(f"{channel.name}: couldn't tell Justin {entry['identifier']} needs him: {line(err, 200)}")
                if reached:
                    entry["pinged"].append(kind)
                    log.info("%s", ping)
            if final and all(entry["text"].get(c.name) == text for c in self.channels) \
                    and all(kind in entry["pinged"] for kind, _ in pings):
                del issues[issue_id]

    # Images for a card.

    def images(self, item):
        """The card's images from Paperclip, as Telegram takes them: up to
        MAX_IMAGE each and ALBUM_BYTES in all, skipping any bigger."""
        out, total = [], 0
        for image in item.get("images") or []:
            if (image.get("size") or 0) > MAX_IMAGE:
                continue
            data, kind = self.paperclip.fetch(f"/api/attachments/{image['id']}/content", MAX_IMAGE)
            if kind not in MEDIA_TYPES or total + len(data) > ALBUM_BYTES:
                continue
            total += len(data)
            out.append({"name": image.get("name"), "type": kind, "data": data, "caption": image.get("title") or ""})
        if out:
            out[0]["caption"] = f"{item['issue']['identifier']} · {out[0]['caption']}".rstrip(" ·")
        return out

    async def send_album(self, channel, key, entry, fetched):
        """A card's images, just before the card."""
        if key not in fetched:
            try:
                fetched[key] = await asyncio.to_thread(self.images, entry["item"])
            except Failure as err:
                self.problem(f"Paperclip: couldn't read {entry['item']['issue']['identifier']}'s images: {err}")
                fetched[key] = []
        if not fetched[key]:
            return
        try:
            refs = await channel.send_album(fetched[key])
        except Exception as err:  # noqa: BLE001 - the card still goes
            self.problem(f"{channel.name}: couldn't send {key}'s images: {line(err, 200)}")
            return
        entry.setdefault("album", {})[channel.name] = refs

    # A pass.

    async def edit_copies(self, entry):
        card = self.card(entry)
        for channel in self.channels:
            refs = (entry.get("sent") or {}).get(channel.name, [])
            if refs and channel.trouble():
                self.problem(f"{channel.name}: couldn't update a message: {channel.trouble()}")
                continue
            for ref in refs:
                try:
                    await channel.edit(ref, card)
                except Exception as err:  # noqa: BLE001 - a channel's trouble shouldn't stop the others
                    self.problem(f"{channel.name}: couldn't update a message: {line(err, 200)}")

    def finish(self, key, entry):
        done = entry.get("done") or {}
        self.status["recent"] = ([{"key": key, "issue": (entry["item"].get("issue") or {}).get("identifier"),
                                   "kind": entry["item"]["kind"], "sent": sorted(entry.get("sent") or {}),
                                   "created": entry["item"].get("created"), "sent_at": entry.get("sent_at") or {},
                                   "via": done.get("via"), "what": done.get("what"), "at": iso(now())}]
                                 + self.status["recent"])[:20]
        del self.state["items"][key]

    async def pass_once(self):
        self.errors = []
        try:
            live = await asyncio.to_thread(self.read)
        except Failure as err:
            self.problem(f"Paperclip: {err}")
            live = None
        async with self.lock:
            if live is not None:
                fetched = {}
                for key, item in sorted(live.items(), key=lambda kv: kv[1]["created"]):
                    entry = self.state["items"].get(key)
                    if entry is None:
                        entry = self.state["items"][key] = {"token": token_of(key), "item": item, "sent": {},
                                                            "selected": default_selection(item)}
                    if entry.get("done"):
                        continue
                    if entry["item"] != item:
                        entry["item"] = item
                        await self.edit_copies(entry)
                    for channel in self.channels:
                        # A channel that's down is said once below, not per item.
                        if channel.name in entry["sent"] or channel.trouble():
                            continue
                        if item.get("images") and channel.name not in entry.get("album", {}):
                            await self.send_album(channel, key, entry, fetched)
                        try:
                            ref = await channel.send(self.card(entry))
                        except Exception as err:  # noqa: BLE001
                            self.problem(f"{channel.name}: couldn't send {key}: {line(err, 200)}")
                            continue
                        entry["sent"][channel.name] = [ref]
                        # When it reached each channel, against when it was asked.
                        entry.setdefault("sent_at", {})[channel.name] = iso(now())
                        log.info("sent %s (%s) to %s", (item.get("issue") or {}).get("identifier") or "an approval",
                                 item["kind"], channel.name)
                        self.save()
                for key in [k for k in self.state["items"] if k not in live]:
                    entry = self.state["items"][key]
                    if not entry.get("done"):
                        try:
                            current = await asyncio.to_thread(self.current, entry["item"])
                        except Failure as err:
                            self.problem(f"Paperclip: {err}")
                            continue
                        if current is not None and current.get("status") == "pending" and entry["item"]["type"] == "approval":
                            continue
                        entry["done"] = outcome_of(entry["item"], current)
                        if entry["done"]["via"]:
                            self.count(entry["done"]["via"])
                        await self.edit_copies(entry)
                    self.finish(key, entry)
                try:
                    await asyncio.to_thread(self.rouse)
                except Failure as err:
                    self.problem(f"Paperclip: {err}")
                await self.clear_holds()
                await self.report()
                self.save()
            for channel in self.channels:
                trouble = channel.trouble()
                if trouble:
                    self.problem(f"{channel.name}: {trouble}")
            if self.errors:
                self.status["last_error"] = "; ".join(dict.fromkeys(self.errors))
                self.status["last_error_at"] = iso(now())
            else:
                self.status["last_ok"] = iso(now())
            self.save_status()

    def count(self, via):
        self.status["answered"][via] = self.status["answered"].get(via, 0) + 1

    def nudge(self):
        """Something changed in Paperclip: read it now, not at the next
        poll. paperclip-events sends SIGHUP for this."""
        self.wake.set()

    async def run(self):
        while True:
            self.wake.clear()
            try:
                await self.pass_once()
                ok = not self.errors
            except Exception:  # noqa: BLE001 - log it and try again soon
                log.exception("pass failed")
                ok = False
            # A pass that went wrong tries again after `retry` seconds, since
            # no event may come to say a channel or Paperclip is back.
            wait = self.poll if ok else min(self.poll, self.retry)
            if self.due is not None:
                # A review comes due a wake before the next poll.
                wait = max(1, min(wait, (self.due - now()).total_seconds() + 1))
            try:
                await asyncio.wait_for(self.wake.wait(), wait)
            except asyncio.TimeoutError:
                pass

    # Presses.

    def prompt_for(self, token, action):
        _, entry = self.entry(token)
        if entry is None:
            return "Answer", "Your answer"
        return text_prompt(entry["item"], action)

    async def press(self, via, token, action, text=None):
        """Answer for a press in via (a channel's name), whose adapter has
        already checked who pressed. Returns (ok, what to tell Justin)."""
        async with self.lock:
            key, entry = self.entry(token)
            if entry is None:
                return False, "That's no longer waiting in Paperclip."
            if entry.get("done"):
                return False, "Already answered."
            item = entry["item"]
            if not supported(item):
                return False, "Answer this one in Paperclip."
            if needs_text(action) and not (text or "").strip():
                return False, "That needs some text."
            if form(item) and action != "s":
                # A form only marks picks; Submit sends them all.
                try:
                    _, question, _, option = form_question(item, action)
                except ValueError as err:
                    return False, str(err)
                qid = question["id"]
                texts = entry.setdefault("texts", {})
                picked = entry.setdefault("picks", {}).setdefault(qid, [])
                if needs_text(action):
                    texts[qid] = trim(text, 4000)
                if option is not None:
                    if option["id"] in picked and not needs_text(action):
                        picked.remove(option["id"])  # a second press clears it
                    elif question.get("selectionMode") != "multi":
                        picked[:] = [option["id"]]
                    elif option["id"] not in picked:
                        picked.append(option["id"])
                # A free-text option's text goes when that option does.
                free = {o.get("id") for o in question.get("options") or [] if o.get("freeText")}
                if free and not free & set(picked) and not question.get("allowOther"):
                    texts.pop(qid, None)
                self.save()
                await self.edit_copies(entry)
                return True, "Kept. Submit sends every answer." if needs_text(action) else ""
            if action.startswith("t"):
                options = options_of(item)
                try:
                    option_id = options[int(action[1:])]["id"]
                except (ValueError, IndexError):
                    return False, "That option isn't on this question any more."
                selected = entry.setdefault("selected", [])
                if option_id in selected:
                    selected.remove(option_id)
                else:
                    selected.append(option_id)
                self.save()
                await self.edit_copies(entry)
                return True, ""
            try:
                method, path, body, what = answer_of(item, action, (text or "").strip(), entry.get("selected") or [],
                                                     entry.get("picks") or {}, entry.get("texts") or {})
            except ValueError as err:
                return False, str(err)
            try:
                await asyncio.to_thread(self.paperclip.call, method, path, body)
            except Failure as err:
                return False, f"Paperclip didn't take it: {line(err, 160)}"
            entry["done"] = {"via": via, "what": what}
            self.count(via)
            log.info("%s answered from %s", (item.get("issue") or {}).get("identifier") or "an approval", via)
            self.save()
            await self.edit_copies(entry)
            self.save_status()
            return True, f"Sent: {line(what, 150)}"


# Telegram, over the Bot API with long polling: nothing reaches us inbound.

class TelegramApi:
    def __init__(self, token, base="https://api.telegram.org"):
        self.token = token
        self.base = base

    def __call__(self, method, params, timeout=30, files=None):
        if files:
            boundary = uuid.uuid4().hex
            data, kind = form_data(params, files, boundary), f"multipart/form-data; boundary={boundary}"
        else:
            data, kind = json.dumps(params).encode(), "application/json"
        req = urllib.request.Request(f"{self.base}/bot{self.token}/{method}", data=data,
                                     method="POST", headers={"Content-Type": kind})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                answer = json.loads(resp.read())
        except urllib.error.HTTPError as err:
            try:
                answer = json.loads(err.read(2000))
            except ValueError:
                answer = {"description": f"HTTP {err.code}"}
        except (urllib.error.URLError, OSError, ValueError) as err:
            raise Failure(f"{method}: can't reach Telegram: {line(getattr(err, 'reason', err), 120)}".replace(self.token, "<token>")) from None
        if not answer.get("ok"):
            raise Failure(f"{method}: {line(answer.get('description') or 'failed', 200)}".replace(self.token, "<token>"))
        return answer.get("result")


class Telegram:
    name = "Telegram"
    # Telegram's limit is 4096 UTF-16 units; emoji count twice.
    LIMIT = 4000

    def __init__(self, api, user, bridge):
        self.api = api
        self.user = int(user)
        self.bridge = bridge
        self.last_poll = None
        self.error = None
        bridge.state.setdefault("telegram", {}).setdefault("prompts", {})

    async def call(self, method, params, timeout=30, files=None):
        if files:
            return await asyncio.to_thread(self.api, method, params, timeout, files)
        return await asyncio.to_thread(self.api, method, params, timeout)

    def markup(self, card):
        rows = [[{"text": label, "callback_data": f"{card['token']}:{action}"} for label, action in row] for row in card["rows"]]
        if card["url"]:
            rows.append([{"text": "Open in Paperclip", "url": card["url"]}])
        return {"inline_keyboard": rows}

    async def send(self, card):
        message = await self.call("sendMessage", {
            "chat_id": self.user, "text": card_text(card, self.LIMIT), "reply_markup": self.markup(card),
            "link_preview_options": {"is_disabled": True},
            # A status message doesn't buzz; only what needs Justin does.
            **({"disable_notification": True} if card.get("quiet") else {})})
        return [message["chat"]["id"], message["message_id"]]

    async def send_album(self, images):
        """Images as one album, or one photo, without a buzz: the card after
        them buzzes. Films go in the same album as videos. Telegram refuses
        some as photos, like a full-page screenshot too tall for one, so
        then they all go as files."""
        def shown(image, kind):
            return "video" if kind == "photo" and image["type"] == "video/mp4" else kind

        for kind in ("photo", "document"):
            try:
                if len(images) == 1:
                    image = images[0]
                    each = shown(image, kind)
                    method = {"photo": "sendPhoto", "video": "sendVideo", "document": "sendDocument"}[each]
                    message = await self.call(method, {
                        "chat_id": self.user, "caption": trim(image["caption"], 1000), "disable_notification": True},
                        timeout=120, files={each: (upload_name(image, 0), image["data"], image["type"])})
                    return [[message["chat"]["id"], message["message_id"]]]
                media = [{"type": shown(image, kind), "media": f"attach://image{n}", "caption": trim(image["caption"], 1000)}
                         for n, image in enumerate(images)]
                messages = await self.call("sendMediaGroup", {
                    "chat_id": self.user, "media": media, "disable_notification": True}, timeout=120,
                    files={f"image{n}": (upload_name(image, n), image["data"], image["type"])
                           for n, image in enumerate(images)})
                return [[m["chat"]["id"], m["message_id"]] for m in messages]
            except Failure as err:
                if kind == "document" or "can't reach" in str(err):
                    raise
                log.info("Telegram wouldn't take the images as photos (%s), so they go as files", err)

    async def edit(self, ref, card):
        try:
            await self.call("editMessageText", {
                "chat_id": ref[0], "message_id": ref[1], "text": card_text(card, self.LIMIT),
                "reply_markup": self.markup(card), "link_preview_options": {"is_disabled": True}})
        except Failure as err:
            if "message is not modified" not in str(err):
                raise

    def trouble(self):
        if self.error:
            return self.error
        if self.last_poll is not None and (now() - self.last_poll).total_seconds() > 120:
            return "no answer from Telegram for 2 minutes"
        return None

    async def say(self, text, reply_to=None, force_reply=False):
        params = {"chat_id": self.user, "text": trim(text, self.LIMIT)}
        if reply_to:
            params["reply_parameters"] = {"message_id": reply_to, "allow_sending_without_reply": True}
        if force_reply:
            params["reply_markup"] = {"force_reply": True}
        return await self.call("sendMessage", params)

    async def handle(self, update):
        prompts = self.bridge.state["telegram"]["prompts"]
        query = update.get("callback_query")
        if query:
            sender = (query.get("from") or {}).get("id")
            chat = ((query.get("message") or {}).get("chat") or {})
            if sender != self.user or chat.get("type") != "private":
                log.warning("ignored a Telegram press from user %s in a %s chat", sender, chat.get("type"))
                return
            token, _, action = (query.get("data") or "").partition(":")
            if needs_text(action):
                title, label = self.bridge.prompt_for(token, action)
                sent = await self.say(f"{title}. {label}: reply to this message with it.", force_reply=True)
                prompts[str(sent["message_id"])] = [token, action]
                # Prompts never answered are dropped, oldest first.
                for old in sorted(prompts, key=int)[:-50]:
                    del prompts[old]
                self.bridge.save()
                await self.call("answerCallbackQuery", {"callback_query_id": query["id"], "text": "Reply with your text"})
                return
            _, notice = await self.bridge.press(self.name, token, action)
            await self.call("answerCallbackQuery", {"callback_query_id": query["id"], "text": trim(notice, 200)})
            return

        message = update.get("message")
        if not message:
            return
        sender = (message.get("from") or {}).get("id")
        chat = message.get("chat") or {}
        if sender != self.user or chat.get("type") != "private":
            log.warning("ignored a Telegram message from user %s in a %s chat", sender, chat.get("type"))
            return
        replied = str((message.get("reply_to_message") or {}).get("message_id"))
        if replied in prompts:
            token, action = prompts.pop(replied)
            self.bridge.save()
            _, notice = await self.bridge.press(self.name, token, action, message.get("text") or "")
            await self.say(notice, reply_to=message.get("message_id"))
            return
        await self.say("I only pass on Paperclip's questions. Answer with the buttons, or reply to my prompt for text.",
                       reply_to=message.get("message_id"))

    async def run(self):
        state = self.bridge.state["telegram"]
        backoff = 5
        while True:
            try:
                updates = await self.call("getUpdates", {
                    "offset": state.get("offset", 0), "timeout": 25,
                    "allowed_updates": ["message", "callback_query"]}, timeout=40)
            except Failure as err:
                self.error = str(err)
                log.warning("Telegram: %s", err)
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 120)
                continue
            backoff = 5
            self.last_poll, self.error = now(), None
            for update in updates or []:
                state["offset"] = update["update_id"] + 1
                try:
                    await self.handle(update)
                except Exception:  # noqa: BLE001 - one bad update shouldn't stop the rest
                    log.exception("Telegram update %s", update.get("update_id"))
                self.bridge.save()


def credential(name):
    return (pathlib.Path(os.environ["CREDENTIALS_DIRECTORY"]) / name).read_text().strip()


async def main():
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    bridge = Bridge(Paperclip(os.environ.get("PAPERCLIP_URL", "http://127.0.0.1:3100"), credential("paperclip-key")),
                    os.environ["STATE_DIR"], os.environ.get("PAPERCLIP_LINK", "").rstrip("/") or None,
                    os.environ.get("COMPANY_PREFIX", "LAB"), int(os.environ.get("POLL_SECONDS", "20")))
    asyncio.get_running_loop().add_signal_handler(signal.SIGHUP, bridge.nudge)
    if not os.environ.get("TELEGRAM_USER"):
        sys.exit("no channel is on: set TELEGRAM_USER")
    bridge.channels.append(Telegram(TelegramApi(credential("telegram-token")), os.environ["TELEGRAM_USER"], bridge))
    log.info("bridging to %s", ", ".join(c.name for c in bridge.channels))
    await asyncio.gather(bridge.run(), *(c.run() for c in bridge.channels))


if __name__ == "__main__":
    asyncio.run(main())

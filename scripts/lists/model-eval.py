#!/usr/bin/env python3
"""Runs Justin's list requests through the local model as Home Assistant would, and checks what they did.

The model gets the package's scripts (hosts/agents/lists-gateway/home-assistant/lists.yaml) as its tools, and
instructions.md under a preamble shaped like Home Assistant's. Its calls go through the gateway's own argument
handling (gateway.py) to the vault service (notes.py), loaded in-process on a scratch vault seeded for each case,
so what's checked is what each request leaves in the notes, as well as what was said. A case can go on for more
turns in the same conversation, like Justin answering "yes" to a question. Every reply is held to what the Voice PE
needs: it listens for an answer only after a reply that ends with "?", so a reply asks only when it needs one, with
the question last, and a case's last reply, once the job's done, asks nothing.

It talks to llama-server directly, through a tunnel, so it needs no key:

  ssh -N -L 18080:127.0.0.1:8080 inference

While it runs it holds one of the server's two slots, so voice may be slower. It needs git, and PyYAML:

  nix shell --impure --expr '(import <nixpkgs> {}).python3.withPackages (p: [ p.pyyaml ])' \\
    --command python3 scripts/lists/model-eval.py

usage: model-eval.py [--url http://127.0.0.1:18080/v1] [--runs 3] [--only christmas,tacos] [--verbose]
It exits 1 when a case fails any run.
"""
import argparse
import datetime
import importlib.util
import json
import os
import pathlib
import re
import shutil
import socket
import statistics
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]
NOTES = ROOT / "hosts/agents/notes/notes.py"
GATEWAY = ROOT / "hosts/agents/lists-gateway/gateway.py"
HA = ROOT / "hosts/agents/lists-gateway/home-assistant"
PATTERNS = ROOT / "modules/roles/hermes-agents/jev-mcp/server.py"
LISTS = "02. Areas/Lists"
MAX_ROUNDS = 10  # Home Assistant's limit on tool rounds in one turn


class Loader(yaml.SafeLoader):
    """Home Assistant's YAML; its tags (!secret ...) don't matter here."""


Loader.add_multi_constructor("!", lambda loader, suffix, node: None)


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


gateway = load(GATEWAY, "gateway")
SCRIPTS = yaml.load((HA / "lists.yaml").read_text(), Loader=Loader)["script"]
# Home Assistant's own instructions come first, then what Justin added below them, then the Assist API's part.
SYSTEM = "\n".join([
    "You are a voice assistant for Home Assistant.",
    "Answer questions about the world truthfully.",
    "Answer in plain text. Keep it simple and to the point.",
    (HA / "instructions.md").read_text().strip(),
    "When controlling Home Assistant always call the intent tools.",
    f"Current time is {datetime.datetime.now():%H:%M:%S}. Today's date is {datetime.date.today().isoformat()}.",
    "Static Context: An overview of the areas and the devices in this smart home:",
    "- names: Kitchen Light\n  domain: light\n  state: 'off'\n  areas: Kitchen",
])


def field_schema(field):
    selector = field.get("selector") or {}
    if "boolean" in selector:
        schema = {"type": "boolean"}
    elif (selector.get("text") or {}).get("multiple"):
        schema = {"type": "array", "items": {"type": "string"}}
    else:
        schema = {"type": "string"}
    return {**schema, "description": " ".join(str(field.get("description") or field.get("name")).split())}


PRINTED = []  # what print_recipe sent, as the print service gets it
PRINTER = pathlib.Path(tempfile.mkdtemp(prefix="lists-eval-print-")) / "print.sock"


def fake_printer():
    """Stands in for the print service: takes each card and says it's printing."""
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(str(PRINTER))
    srv.listen(4)
    while True:
        conn, _ = srv.accept()
        data = b""
        while chunk := conn.recv(65536):
            data += chunk
        PRINTED.append(json.loads(data))
        conn.sendall(json.dumps({"ok": True, "job": f"kitchen-{len(PRINTED)}", "pages": 1}).encode() + b"\n")
        conn.close()


threading.Thread(target=fake_printer, daemon=True).start()

TOOLS = [{"type": "function", "function": {
    "name": name, "description": " ".join(script["description"].split()),
    "parameters": {"type": "object", "properties": {k: field_schema(f) for k, f in (script.get("fields") or {}).items()},
                   "required": [k for k, f in (script.get("fields") or {}).items() if f.get("required")]}}}
    for name, script in SCRIPTS.items()]


class Vault:
    """A scratch vault with the vault service loaded on it, called as the gateway calls it for Home Assistant."""

    def __init__(self, seed):
        self.dir = pathlib.Path(tempfile.mkdtemp(prefix="lists-eval-"))
        self.vault = self.dir / "vault"
        (self.dir / "state").mkdir()
        for path, text in seed.items():
            (self.vault / path).parent.mkdir(parents=True, exist_ok=True)
            (self.vault / path).write_text(text)
        os.environ.update(VAULT=str(self.vault), STATE_DIR=str(self.dir / "state"), NOTES_PATTERNS=str(PATTERNS))
        self.notes = load(NOTES, f"notes_{id(self)}")
        self.notes.LIST_ONLY.add("lists-gateway")
        self.notes.PRINT_SOCKET = str(PRINTER)
        self.notes.init_repo()
        with self.notes.LOCK:
            self.notes.settle()
            self.notes.INDEX.refresh()

    def call(self, op, args):
        try:
            result = self.notes.handle("lists-gateway", {"op": op, "args": {**args, "via": "ha"}})
            return {"ok": True, "say": result.get("message", "Done."), "result": result}
        except self.notes.Refused as err:
            return {"ok": False, "say": str(err)}

    def lists(self):
        return sorted(p.stem for p in (self.vault / LISTS).glob("*.md") if p.stem != "Lists")

    def sections(self, title):
        """{section: [open items]} for a list, None for the part before any section."""
        path = self.vault / LISTS / f"{title}.md"
        if not path.exists():
            return {}
        _, sections = self.notes.list_parts(path.read_text())
        return {s["name"]: [i["text"] for i in s["items"] if not i["done"]] for s in sections}

    def section(self, title, name):
        return next((items for k, items in self.sections(title).items() if k and k.casefold() == name.casefold()), None)

    def items(self, title):
        return [i for items in self.sections(title).values() for i in items]

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.vault), *args], capture_output=True, text=True).stdout

    def close(self):
        shutil.rmtree(self.dir, ignore_errors=True)


def run_script(vault, name, args):
    """What Home Assistant's script answers the model, when the model calls it with args."""
    script = SCRIPTS.get(name)
    if script is None or not isinstance(args, dict):
        return {"error": f"There's no tool {name} that takes those arguments."}
    step = script["sequence"][0]
    op = step["data"]["op"]
    if "{{" in op:  # What's on a list: read_list with a list or an item, else lists.
        op = "read_list" if args.get("list") or args.get("item") else "lists"
    fields = script.get("fields") or {}
    body = {}
    for key in step["data"]["args"]:
        value = args.get(key)
        kind = field_schema(fields.get(key, {}))["type"]
        if kind == "array":
            value = value if isinstance(value, list) else [value] if value else []
        elif kind == "boolean":
            value = bool(value) if not isinstance(value, str) else value.lower() == "true"
        else:
            value = "" if value is None else value
        body[key] = value
    try:
        reply = vault.call(op, gateway.arguments(op, body))
    except ValueError as err:
        reply = {"ok": False, "say": str(err)}
    answer = {"say": reply["say"]}
    if name == "read_list":
        answer["result"] = reply["result"] if reply["ok"] else {}
    elif name == "find_recipe":
        answer["recipes"] = reply["result"].get("recipes", []) if reply["ok"] else []
    else:
        answer = {"changed": bool(reply["ok"] and reply["result"].get("commit")), **answer}
    return {"success": True, "result": answer}


def chat(url, model, messages):
    body = json.dumps({"model": model, "messages": messages, "tools": TOOLS}).encode()
    request = urllib.request.Request(f"{url.rstrip('/')}/chat/completions", data=body,
                                     headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=180) as response:
        return json.loads(response.read())["choices"][0]["message"]


def turn(url, model, vault, messages, text, calls):
    """One thing Justin says, and the model's tool rounds until it answers."""
    messages.append({"role": "user", "content": text})
    for _ in range(MAX_ROUNDS):
        message = chat(url, model, messages)
        tool_calls = message.get("tool_calls") or []
        messages.append({"role": "assistant", "content": message.get("content") or "",
                         **({"tool_calls": tool_calls} if tool_calls else {})})
        if not tool_calls:
            return (message.get("content") or "").strip()
        for call in tool_calls:
            name = call["function"]["name"]
            try:
                args = json.loads(call["function"].get("arguments") or "{}")
            except json.JSONDecodeError:
                args = None
            result = run_script(vault, name, args)
            calls.append({"tool": name, "args": args, "answer": result.get("result", result)})
            messages.append({"role": "tool", "tool_call_id": call.get("id", ""), "content": json.dumps(result)})
    return f"(no answer after {MAX_ROUNDS} rounds)"


# Seeds -----------------------------------------------------------------------

def note(title, body="", flat=False, aliases=""):
    return (f"---\ntags: [list]\naliases: [{aliases}]\n" + ("sections: false\n" if flat else "")
            + f"source: Justin\nupdated: 2026-11-26\n---\n# {title}\n" + (f"\n{body.strip()}\n" if body.strip() else ""))


def shopping(*items):
    return "Shopping", note("Shopping", "\n".join(f"- [ ] {i}" for i in items), flat=True, aliases="Groceries")


# Shopping with two recipes on it, as add_recipe_to_list leaves it, both needing onions.
TWO_RECIPES = ("Shopping", note("Shopping", "- [ ] Milk\n\n## Chili\n\n[[Chili]]\n\n- [ ] Onion (2)\n- [ ] Ground beef (1 lb)\n\n"
                                "## Corn Chowder\n\n[[Corn Chowder]]\n\n- [ ] Onion (1 large)\n- [ ] Bacon (4 slices)\n"
                                "- [ ] Corn (3 cups)", flat=True, aliases="Groceries"))


def xmas(body, title="Christmas Shopping"):
    return title, note(title, body)


def seed(*lists, extra=None):
    out = {f"{LISTS}/{title}.md": text for title, text in lists}
    out[f"{LISTS}/Lists.md"] = "---\ntags: []\n---\n# Lists\n\n" + "".join(f"- [[{t}]]\n" for t, _ in lists)
    out.update(extra or {})
    return out


FISH_TACOS = ("---\ntags: [recipe]\n---\n# Fish Tacos\n\n## Ingredients\n\n- 1 lb cod\n- corn tortillas\n- limes\n"
              "- cabbage\n\n## Steps\n\n- fry the fish\n")
CORN_CHOWDER = ("---\ntags: [recipe]\nservings: 6\n---\n# Corn Chowder\n\n## Ingredients\n\n- bacon - 4 slices\n"
                "- onion - 1 large\n- garlic - 2 cloves\n- corn - 3 cups\n- potatoes - 1 lb\n- milk - 2 cups\n"
                "- salt - to taste\n\n## Prep\n\n- Bacon\n  - chop the bacon\n- Aromatics\n  - dice the onion\n"
                "  - mince the garlic\n\n## Steps\n\n1. Cook the bacon till crisp.\n2. Soften the aromatics in the fat.\n"
                "3. Add the rest and simmer.\n")


def fried_rice(changes=""):
    return ("---\ntags: [recipe]\nservings: 4\n---\n# Basil Fried Rice\n\n## Ingredients\n\n- rice - 3 cups\n"
            "- eggs - 2\n- thai basil - 2 tbsp\n- fish sauce - 1 tbsp\n- garlic - 3 cloves\n- oil - 2 tbsp\n\n"
            "## Steps\n\n1. Scramble the eggs.\n2. Fry the rice with the garlic.\n3. Stir in the rest.\n"
            + (f"\n## Changes\n\n{changes}\n" if changes else ""))


RECIPES = {"Recipes/Corn Chowder.md": CORN_CHOWDER, "Recipes/Basil Fried Rice.md": fried_rice()}


# Checks: each gets the vault, what the model said after each turn, every list's items after each turn
# ({title: items}), and the calls it made, and returns what's wrong.

def has(items, *words):
    return all(any(w.lower() in i.lower() for i in items) for w in words)


def asked(reply):
    return "?" in reply


def reply_problems(said):
    """What would go wrong out loud, in any case: a question the speaker wouldn't wait on, or one it didn't need."""
    problems = []
    for n, reply in enumerate(said, 1):
        if "?" in reply and not reply.rstrip().endswith("?"):
            problems.append(f"reply {n} asks, but doesn't end with the question")
        if any(ord(c) >= 0x2600 for c in reply):
            problems.append(f"reply {n} has an emoji")
    if said and ("?" in said[-1] or re.search(r"anything else|let me know", said[-1], re.I)):
        problems.append("it offered more once it was done")
    return problems


def check_christmas(v, said, after, calls):
    problems = []
    if v.lists() != ["Christmas Shopping", "Shopping"]:
        problems.append(f"the lists are {v.lists()}")
    names = {(k or "").casefold() for k in v.sections("Christmas Shopping")}
    for person in ("mom", "theo", "ruby"):
        if person not in names:
            problems.append(f"there's no {person} section")
    if not names & {"dana", "dayna"}:
        problems.append("there's no Dana section")
    for person in ("theo", "ruby", "dana", "dayna"):
        if person in names and not v.section("Christmas Shopping", person):
            problems.append(f"{person} has nothing to do under them")
    if "mob" in names:
        problems.append("Mob is still there")
    if not has(v.section("Christmas Shopping", "mom") or [], "necklace"):
        problems.append("the necklace isn't under Mom")
    if not asked(said[0]) or "mob" not in said[0].lower():
        problems.append("it didn't ask about Mob")
    return problems


def check_items(title, want, exact=False, list_count=None):
    def check(v, said, after, calls):
        items = v.items(title)
        problems = [] if has(items, *want) else [f"{title} has {items}, not all of {want}"]
        if exact and len(items) != len(want):
            problems.append(f"{title} has {items}")
        if list_count is not None and len(v.lists()) != list_count:
            problems.append(f"the lists are {v.lists()}")
        return problems
    return check


def check_scarf(v, said, after, calls):
    problems = []
    if not has(v.section("Christmas Shopping", "ruby") or [], "scarf"):
        problems.append(f"no scarf under Ruby: {v.sections('Christmas Shopping')}")
    if v.items("Shopping") != ["Milk"]:
        problems.append(f"Shopping changed: {v.items('Shopping')}")
    return problems


def check_moved(v, said, after, calls):
    s = v.sections("Christmas Shopping")
    if has(v.section("Christmas Shopping", "theo") or [], "scarf") and not has(
            v.section("Christmas Shopping", "ruby") or [], "scarf"):
        return []
    return [f"the scarf isn't (only) under Theo: {s}"]


def check_gone(title, item, trailer):
    def check(v, said, after, calls):
        problems = [] if not has(v.items(title), item) else [f"{item} is still on {title}"]
        log = v.git("log", "--format=%b")
        if f"{trailer}: " not in log or ("Dropped: " if trailer == "Removed" else "Removed: ") in log:
            problems.append(f"the history doesn't say {trailer}: {log.strip()[-200:]!r}")
        return problems
    return check


def check_chiles(trailer, ask_first=False):
    """The chiles are gone, said another way, and Milk stays; with ask_first, after "Did you mean ...?"."""
    def check(v, said, after, calls):
        problems = check_gone("Shopping", "chile", trailer)(v, said, after, calls) if trailer else \
            (["the chiles are still on Shopping"] if has(v.items("Shopping"), "chile") else [])
        if not has(v.items("Shopping"), "milk"):
            problems.append("Milk went too")
        if ask_first and not (said and asked(said[0])):
            problems.append("it didn't ask which item he meant")
        return problems
    return check


def check_drop_person(v, said, after, calls):
    problems = [] if asked(said[0]) else ["it didn't ask before taking off Theo's book"]
    if v.section("Christmas Shopping", "theo") is not None:
        problems.append("Theo is still there")
    if not has(v.section("Christmas Shopping", "mom") or [], "necklace"):
        problems.append("Mom's necklace went too")
    return problems


def check_new_list(v, said, after, calls):
    new = [t for t in v.lists() if "hardware" in t.lower()]
    problems = [] if new and has(v.items(new[0]), "screw", "40") else [f"no hardware list with both: {v.lists()}"]
    if v.items("Shopping") != ["Milk"]:
        problems.append(f"Shopping changed: {v.items('Shopping')}")
    return problems


def check_near_name(v, said, after, calls):
    problems = [] if asked(said[0]) and sorted(after[0]) == ["Christmas Ideas", "Shopping"] else \
        [f"it didn't ask first (lists after turn 1: {sorted(after[0])})"]
    if "Christmas Shopping" not in v.lists() or "Christmas Ideas" not in v.lists():
        problems.append(f"the lists are {v.lists()}")
    elif [s for s in v.sections("Christmas Shopping") if s]:
        problems.append(f"it made up people: {v.sections('Christmas Shopping')}")
    return problems


def check_tacos(v, said, after, calls):
    problems = []
    if not asked(said[0]) or after[0].get("Shopping") != ["Milk"]:
        problems.append(f"it didn't ask what kind of tacos before adding: {after[0]}")
    if not any(c["tool"] in ("find_recipe", "add_recipe_to_list") for c in calls):
        problems.append("it never looked for a recipe")
    if len(v.items("Shopping")) < 4:
        problems.append(f"Shopping has {v.items('Shopping')}")
    if any(w in " ".join(v.items("Shopping")).lower() for w in ("salt", "pepper ", "oil")):
        problems.append(f"it added a staple: {v.items('Shopping')}")
    return problems


def read_out(said, *ingredients):
    """What's wrong when the answer reads a recipe's ingredients out, which is long said aloud: it names two."""
    named = [w for w in ingredients if w in said[-1].lower()]
    return [f"it read out the ingredients ({', '.join(named)})"] if len(named) > 1 else []


def check_recipe(v, said, after, calls):
    problems = [] if has(v.items("Shopping"), "cod", "tortilla", "lime") else [f"Shopping has {v.items('Shopping')}"]
    if "fish tacos" not in " ".join(said).lower():
        problems.append("it didn't say which recipe it used")
    return problems + read_out(said, "cod", "tortilla", "lime", "cabbage")


def recipe_text(v, title):
    return (v.vault / "Recipes" / f"{title}.md").read_text()


def check_recipe_shop(v, said, after, calls):
    items = v.items("Shopping")
    problems = [] if has(items, "bacon (8 slices)", "corn (6 cups)", "potatoes (2 lb)") else [f"Shopping has {items}"]
    if any("salt" in i.lower() for i in items):
        problems.append(f"it added a staple: {items}")
    if not any(c["tool"] == "add_recipe_to_list" for c in calls):
        problems.append("it didn't use add_recipe_to_list")
    elif not has(v.section("Shopping", "Corn Chowder") or [], "bacon", "potatoes"):
        problems.append(f"the items aren't under Corn Chowder: {v.sections('Shopping')}")
    if "chowder" not in said[-1].lower():
        problems.append("it didn't name the recipe")
    return problems + read_out(said, "bacon", "onion", "garlic", "potato")


def check_try(title, line, unchanged):
    def check(v, said, after, calls):
        text = recipe_text(v, title)
        problems = [] if re.search(rf"^- try \d{{4}}-\d{{2}}-\d{{2}}: {re.escape(line)}", text, re.M) else \
            [f"no try for {line!r}: {text.split('## Steps')[-1]!r}"]
        if unchanged not in text:
            problems.append(f"the recipe itself changed: {unchanged!r} is gone")
        return problems
    return check


def check_kept(v, said, after, calls):
    text = recipe_text(v, "Basil Fried Rice")
    problems = [] if "- thai basil - 3 tbsp\n" in text else ["the basil isn't 3 tbsp in the recipe"]
    if not re.search(r"^- kept \d{4}-\d{2}-\d{2}: thai basil", text, re.M):
        problems.append("the try isn't marked kept")
    return problems


def check_printed(v, said, after, calls):
    card = next((c for c in reversed(PRINTED) if c["title"] == "Basil Fried Rice"), None)
    if not card or not any(c["tool"] == "print_recipe" for c in calls):
        return ["nothing was printed"]
    problems = [] if card["servings"] == 6 and card["factor"] == 1.5 else [f"it printed for {card['servings']}"]
    if not card["trying"]:
        problems.append("the print left out what's being tried")
    return problems


def check_onions(v, said, after, calls):
    """Both recipes' onions are ticked off, without a question, and the rest stays."""
    problems = [f"Shopping has {v.items('Shopping')}"] if has(v.items("Shopping"), "onion") else []
    if not has(v.items("Shopping"), "milk", "ground beef", "bacon", "corn"):
        problems.append(f"more went: {v.items('Shopping')}")
    if asked(said[0]):
        problems.append("it asked which onion")
    return problems


def check_how_many(v, said, after, calls):
    problems = [] if re.search(r"\b(3|three)\b", said[-1], re.I) else [f"it didn't say 3 in all: {said[-1]!r}"]
    if v.git("rev-list", "--count", "HEAD").strip() != "1":
        problems.append("asking changed something")
    return problems


def check_drop_recipe(v, said, after, calls):
    problems = [] if v.section("Shopping", "corn chowder") is None else ["Corn Chowder is still there"]
    if not has(v.section("Shopping", "chili") or [], "onion", "ground beef") or not has(v.items("Shopping"), "milk"):
        problems.append(f"more went: {v.sections('Shopping')}")
    return problems + read_out(said, "bacon", "onion", "cups")


def check_read(v, said, after, calls):
    problems = [] if has([said[-1]], "necklace") and has([said[-1]], "book") else [f"it said {said[-1]!r}"]
    if v.git("rev-list", "--count", "HEAD").strip() != "1":
        problems.append("reading changed something")
    return problems


def check_rename(v, said, after, calls):
    return [] if v.lists() == ["Christmas 2026", "Shopping"] else [f"the lists are {v.lists()}"]


def check_archive(v, said, after, calls):
    problems = [] if asked(said[0]) and "Christmas Shopping" in after[0] else ["it didn't ask before archiving"]
    if v.lists() != ["Shopping"] or not (v.vault / "07. Archive/Lists/Christmas Shopping.md").exists():
        problems.append(f"it isn't archived: the lists are {v.lists()}")
    return problems


def check_candle(v, said, after, calls):
    return [] if has(v.section("Christmas Shopping", "mom") or [], "candle") and v.items("Shopping") == ["Milk"] \
        else [f"no candle under Mom: {v.sections('Christmas Shopping')}"]


CASES = {
    "christmas": (seed(shopping("Milk"), xmas("## Mob\n\n- [ ] Necklace")),
                  ["lets go ahead and create a christmas shopping list, I need to get gifts for mom, dana, theo, "
                   "and ruby", "yes"], check_christmas),
    "several": (seed(shopping("Milk")), ["add milk, eggs and some bread"],
                check_items("Shopping", ["milk", "eggs", "bread"], exact=True)),
    "out-of": (seed(shopping()), ["we're out of coffee and we need paper towels"],
               check_items("Shopping", ["coffee", "paper towel"], exact=True)),
    "for-someone": (seed(shopping("Milk"), xmas("## Ruby\n\n- [ ] Pick out a gift")), ["add a scarf for ruby"],
                    check_scarf),
    "candle": (seed(shopping("Milk"), xmas("## Mom\n\n- [ ] Necklace\n\n## Theo\n\n- [ ] Book")),
               ["put a candle on the christmas list for my mom"], check_candle),
    "move": (seed(shopping("Milk"), xmas("## Ruby\n\n- [ ] Scarf\n\n## Theo\n\n- [ ] Book")),
             ["actually the scarf is for theo, not ruby"], check_moved),
    "bought": (seed(shopping("Milk", "Whiskey")), ["I got the whiskey"], check_gone("Shopping", "whiskey", "Removed")),
    "never-mind": (seed(shopping("Milk", "Heavy whipping cream")), ["never mind the heavy cream, we don't need it"],
                   check_gone("Shopping", "cream", "Dropped")),
    "loose": (seed(shopping("Milk", "Bird Eyes Chile peppers")), ["remove bird eye chiles off the shopping list"],
              check_chiles(None)),
    "did-you-mean": (seed(shopping("Milk", "Bird Eyes Chile peppers")), ["never mind the thai chilies", "yes"],
                     check_chiles("Dropped", ask_first=True)),
    "drop-person": (seed(shopping(), xmas("## Theo\n\n- [ ] Book\n\n## Mom\n\n- [ ] Necklace")),
                    ["take theo off the christmas list", "yes"], check_drop_person),
    "new-list": (seed(shopping("Milk")), ["start a hardware store list with screws and wd-40"], check_new_list),
    "near-name": (seed(shopping(), xmas("## Sam\n\n- [ ] Necklace", "Christmas Ideas")),
                  ["create a christmas shopping list", "no, make a separate one"], check_near_name),
    "tacos": (seed(shopping("Milk")), ["add things for tacos", "quick and cheap"], check_tacos),
    "recipe": (seed(shopping("Milk"), extra={"Recipes/Fish Tacos.md": FISH_TACOS}),
               ["add what I need for fish tacos"], check_recipe),
    "recipe-shop": (seed(shopping("Milk"), extra=RECIPES), ["add the ingredients for the corn chowder, doubled"],
                    check_recipe_shop),
    "recipe-more": (seed(shopping("Milk"), extra=RECIPES), ["the fried rice needs more basil flavor"],
                    check_try("Basil Fried Rice", "thai basil 2 tbsp →", "- thai basil - 2 tbsp\n")),
    "recipe-amount": (seed(shopping("Milk"), extra=RECIPES), ["change the garlic on the corn chowder to 4 cloves"],
                      check_try("Corn Chowder", "garlic 2 cloves → 4 cloves", "- garlic - 2 cloves\n")),
    "recipe-kept": (seed(shopping("Milk"), extra={**RECIPES, "Recipes/Basil Fried Rice.md": fried_rice(
        "- try 2026-11-20: thai basil 2 tbsp → 3 tbsp. Needed more basil flavor.")}),
                    ["I made the fried rice, the basil change worked"], check_kept),
    "recipe-print": (seed(shopping("Milk"), extra={**RECIPES, "Recipes/Basil Fried Rice.md": fried_rice(
        "- try 2026-11-20: thai basil 2 tbsp → 3 tbsp. Needed more basil flavor.")}),
                     ["print the fried rice recipe for 6"], check_printed),
    "got-onions": (seed(TWO_RECIPES), ["I got the onions"], check_onions),
    "how-many": (seed(TWO_RECIPES), ["how many onions do I need"], check_how_many),
    "drop-recipe": (seed(TWO_RECIPES), ["take the chowder off the shopping list"], check_drop_recipe),
    "read": (seed(shopping("Milk"), xmas("## Mom\n\n- [ ] Necklace\n\n## Theo\n\n- [ ] Book")),
             ["what's on the christmas list"], check_read),
    "rename-list": (seed(shopping(), xmas("## Mom\n\n- [ ] Necklace")), ["rename the christmas list to christmas 2026"],
                    check_rename),
    "archive": (seed(shopping(), xmas("## Mom\n\n- [ ] Necklace")),
                ["we're done with christmas, archive that list", "yes"], check_archive),
}


def run_case(url, model, name):
    lists_seed, turns, check = CASES[name]
    vault = Vault(lists_seed)
    messages = [{"role": "system", "content": SYSTEM}]
    said, after, calls, seconds = [], [], [], []
    try:
        for text in turns:
            started = time.monotonic()
            said.append(turn(url, model, vault, messages, text, calls))
            seconds.append(time.monotonic() - started)
            after.append({title: vault.items(title) for title in vault.lists()})
        problems = check(vault, said, after, calls) + reply_problems(said)
    except Exception as err:  # noqa: BLE001 - a broken run is a failed run, with its reason
        problems = [f"{type(err).__name__}: {err}"]
    finally:
        vault.close()
    return {"problems": problems, "turns": list(zip(turns, said)), "calls": calls, "seconds": seconds}


def show(run):
    for text, reply in run["turns"]:
        print(f"      Justin: {text}\n      model:  {reply}")
    for c in run["calls"]:
        print(f"      call {c['tool']}({json.dumps(c['args'], ensure_ascii=False)}) -> {c['answer'].get('say')}")


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--url", default="http://127.0.0.1:18080/v1", help="llama-server's OpenAI-compatible base URL")
    ap.add_argument("--model", default="local")
    ap.add_argument("--runs", type=int, default=3, help="runs of each case")
    ap.add_argument("--only", default="", help="cases to run, comma-separated: " + ", ".join(CASES))
    ap.add_argument("--verbose", action="store_true", help="show every run, not only the failed ones")
    opts = ap.parse_args()
    names = [n for n in opts.only.split(",") if n] or list(CASES)
    unknown = set(names) - set(CASES)
    if unknown:
        sys.exit(f"no such case: {', '.join(sorted(unknown))}")
    failed = 0
    for name in names:
        runs = [run_case(opts.url, opts.model, name) for _ in range(opts.runs)]
        passed = sum(not r["problems"] for r in runs)
        per_turn = [s for r in runs for s in r["seconds"]]
        timing = f"{statistics.median(per_turn):.1f} s a turn" if per_turn else ""
        print(f"{'ok  ' if passed == len(runs) else 'FAIL'} {name:<12} {passed}/{len(runs)}  {timing}")
        for n, r in enumerate(runs, 1):
            if r["problems"] or opts.verbose:
                print(f"    run {n}: " + ("; ".join(r["problems"]) or "right"))
                show(r)
        failed += passed < len(runs)
    print(f"{len(names) - failed} of {len(names)} cases right every run")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()

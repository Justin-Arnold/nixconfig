#!/usr/bin/env python3
"""Checks Home Assistant's side of the lists against the gateway.

Every operation the package's scripts, automation and intent script send
through rest_command.lists has to be one the gateway takes, with arguments
it takes for that operation; every script field has to reach the gateway;
the fixed sentences have to parse and match the intent script; and the
model's instructions have to name every script, since a script's id is the
tool's name.

usage: test.py <gateway.py> <lists.yaml> <sentences.yaml> <instructions.md>
"""
import importlib.util
import pathlib
import re
import sys

import yaml

GATEWAY, PACKAGE, SENTENCES, INSTRUCTIONS = (pathlib.Path(a) for a in sys.argv[1:5])
failures = []


def check(what, ok):
    print(("ok   " if ok else "FAIL ") + what)
    if not ok:
        failures.append(what)


class Loader(yaml.SafeLoader):
    """Home Assistant's YAML: its tags (!secret, !include ...) load as markers."""


for tag in ("!secret", "!include", "!include_dir_named", "!include_dir_list", "!include_dir_merge_named",
            "!include_dir_merge_list", "!env_var", "!input"):
    Loader.add_constructor(tag, lambda loader, node, tag=tag: (tag, loader.construct_scalar(node)))

spec = importlib.util.spec_from_file_location("gateway", GATEWAY)
gateway = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gateway)
ARGS = gateway.ARGS

package = yaml.load(PACKAGE.read_text(), Loader=Loader)
check("the package has the rest command, the intent script, the automation and the scripts",
      {"rest_command", "intent_script", "automation", "script"} <= set(package))
rest = package["rest_command"]["lists"]
check("rest_command.lists posts to the gateway with the key from secrets.yaml",
      rest["url"] == "https://lists.lab118.xyz/v1/{{ op }}" and rest["method"] == "post"
      and rest["headers"]["authorization"] == ("!secret", "lists_auth"))


def calls(steps):
    """Every rest_command.lists step in a list of steps, however deep."""
    for step in steps or []:
        if not isinstance(step, dict):
            continue
        if step.get("action") == "rest_command.lists":
            yield step
        for key in ("then", "else", "sequence", "default"):
            yield from calls(step.get(key))
        for option in step.get("choose") or []:
            yield from calls(option.get("sequence"))


def ops_of(op):
    """The operations a call's op can be: itself, or each quoted name a template can give (not a dict's keys)."""
    if "{{" not in op:
        return [op]
    return re.findall(r"'([a-z_]+)'(?!\s*:)", op)


def check_call(where, step):
    ops = ops_of(step["data"]["op"])
    args = set(step["data"].get("args") or {})
    check(f"{where} calls only the gateway's operations ({', '.join(ops)})", ops and all(op in ARGS for op in ops))
    takes = set().union(*(ARGS.get(op, set()) for op in ops))
    check("  ...with arguments they take", args <= takes)
    return ops, args


for name, intent in package["intent_script"].items():
    for step in calls(intent["action"]):
        check_call(f"the intent script {name}", step)

automation = package["automation"][0]
for step in calls(automation["actions"]):
    ops, _ = check_call("the automation", step)
    ids = {t["id"] for t in automation["triggers"]}
    keys = set(re.findall(r"'([a-z_]+)'\s*:", step["data"]["op"]))
    check("  ...and every trigger has an operation", ids == keys)
check("the automation hands what it can't do to the model", "conversation.process" in str(automation["actions"])
      and "trigger.sentence" in str(automation["actions"]))
check("the automation doesn't start lists (the model does that better)", "create_list" not in str(automation))

instructions = INSTRUCTIONS.read_text()
for name, script in package["script"].items():
    found = list(calls(script["sequence"]))
    check(f"the script {name} calls the gateway once", len(found) == 1)
    if not found:
        continue
    ops, args = check_call(f"the script {name}", found[0])
    fields = set(script.get("fields") or {})
    check("  ...passes every field on", fields <= args)
    check("  ...describes itself and each field for the model", bool(script.get("description"))
          and all(f.get("description") for f in (script.get("fields") or {}).values()))
    answer = next((s["variables"]["answer"] for s in script["sequence"] if "answer" in (s.get("variables") or {})), {})
    want = {"say"} | ({"sent"} if ops == ["print_recipe"] else set()
                      if set(ops) <= {"read_list", "lists", "find_recipe"} else {"changed"})
    check("  ...answers the model with say, and changed when it can change a note (sent when it prints)",
          want <= set(answer)
          and any("stop" in s and s.get("response_variable") == "answer" for s in script["sequence"]))
    check("  ...and the instructions name it", re.search(rf"\b{name}\b", instructions) is not None)
named = set(re.findall(r"\b([a-z]+(?:_[a-z]+)+)\b", instructions)) - {"with_items", "to_section"}
check("the instructions name no tool that isn't a script", named <= set(package["script"]))

sentences = yaml.load(SENTENCES.read_text(), Loader=Loader)
check("the fixed sentences are for the intent script", set(sentences["intents"]) == set(package["intent_script"]))
values = sentences["lists"]["item"]["values"]
check("  ...with their items, each once", len(values) > 100 and len(values) == len(set(values)))
check("  ...and Home Assistant's own Shopping List sentences turned off",
      sentences["lists"].get("shopping_list_item") == {"values": []})

if failures:
    sys.exit(f"{len(failures)} check(s) failed")
print("all checks passed")

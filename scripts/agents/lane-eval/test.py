#!/usr/bin/env python3
"""Tests for lane-eval: every task's checks fail on its starting code and
pass on its solution, its own tests pass on both, the logs answer matches
the generator, and every task's class is one the routing table has.

usage: test.py <routing.json>
"""
import importlib.util
import json
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile

HERE = pathlib.Path(__file__).resolve().parent
failures = 0


def ok(what, condition, detail=""):
    global failures
    print(("ok   " if condition else "FAIL ") + what + ("" if condition else f": {detail}"))
    failures += not condition


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


lane_eval = load("lane_eval", HERE / "lane-eval.py")
routing = json.loads(pathlib.Path(sys.argv[1]).read_text())
tasks = lane_eval.tasks()

names = [t["name"] for t in tasks]
ok("task names are unique", len(names) == len(set(names)), names)
for task in tasks:
    name = task["name"]
    ok(f"{name}: its class is in the routing table", task["class"] in routing["classes"], task["class"])
    for path in (HERE / "tasks" / name / "TASK.md", HERE / "checks" / f"{name}.test.mjs", HERE / "solutions" / name):
        ok(f"{name}: has {path.relative_to(HERE)}", path.exists())


def visible_tests(folder):
    if not list(folder.glob("*.test.js")):
        return True, ""
    run = subprocess.run(["node", "--test", "--test-reporter=tap"], cwd=folder, capture_output=True, text=True, timeout=300)
    return run.returncode == 0, run.stdout[-600:]


with tempfile.TemporaryDirectory() as scratch:
    checkout = pathlib.Path(scratch) / "agent-scratch"
    lane_eval.sync(checkout)
    ok("sync writes the README", (checkout / "eval" / "README.md").is_file())
    for task in tasks:
        name = task["name"]
        folder = checkout / "eval" / name
        passes, log = visible_tests(folder)
        ok(f"{name}: its own tests pass on the starting code", passes, log)
        score = lane_eval.check(name, checkout)
        ok(f"{name}: the starting code fails some checks ({score['passed']}/{task['checks']})",
           score["passed"] < task["checks"] and "error" not in score, score)
        shutil.copytree(HERE / "solutions" / name, folder, dirs_exist_ok=True)
        passes, log = visible_tests(folder)
        ok(f"{name}: its own tests pass on the solution", passes, log)
        score = lane_eval.check(name, checkout)
        ok(f"{name}: the solution passes all {task['checks']} checks", score["passed"] == task["checks"]
           and not score["failures"], score)
    missing = lane_eval.check("duration", pathlib.Path(scratch) / "nowhere")
    ok("a missing folder scores 0 and says why", missing["passed"] == 0 and "error" in missing, missing)

    broken = checkout / "eval" / "duration" / "duration.js"
    broken.write_text("export const parseDuration = ;\n")
    score = lane_eval.check("duration", checkout)
    ok("code that doesn't load scores 0 and says why", score["passed"] == 0 and "error" in score, score)

_, answer = load("logs_gen", HERE / "logs_gen.py").generate()
expected = dict(re.findall(r'(\w+): "([^"]+)"', re.search(r"EXPECTED = \{([^}]*)\}", (HERE / "checks" / "logs.test.mjs").read_text()).group(1)))
ok("the logs check expects what the generator wrote", expected == {k: str(v) for k, v in answer.items()}, (expected, answer))
ok("the logs solution says the same", (HERE / "solutions" / "logs" / "ANSWER.md").read_text()
   == "request: {request}\nservice: {service}\ncause: {cause}\n".format(**answer))

print(f"\n{failures} failed" if failures else "\nall passed")
sys.exit(1 if failures else 0)

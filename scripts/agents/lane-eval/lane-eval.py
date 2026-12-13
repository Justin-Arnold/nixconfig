#!/usr/bin/env python3
"""lane-eval: the lane eval's tasks, and the checks that score them.

  lane-eval tasks                    every task as JSON: name, class, title
                                     and how many checks it has
  lane-eval check <task> <checkout>  runs the task's checks against
                                     <checkout>/eval/<task> and prints the
                                     score as JSON
  lane-eval sync <checkout>          writes every task into <checkout>/eval/,
                                     in a checkout of agent-scratch, to commit

A task is what a lane gets: eval/<task>/TASK.md in agent-scratch, with its
code and its own tests. The checks stay here, so a lane works from the task
and never sees what it's scored on. Each check is a Node test file, and the
score is how many of its tests pass.
"""
import importlib.util
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile

HERE = pathlib.Path(os.environ.get("LANE_EVAL_HOME") or pathlib.Path(__file__).resolve().parent)
NODE = os.environ.get("LANE_EVAL_NODE", "node")
TIMEOUT = 300

README = """# Lane eval

Each folder here is one task of the agents' lane eval, described in its
`TASK.md`. Every lane gets the same task on its own branch, and its pull
request is scored and closed, never merged.
"""


def tasks():
    return json.loads((HERE / "tasks.json").read_text())


def task_named(name):
    for task in tasks():
        if task["name"] == name:
            return task
    sys.exit(f"no task {name}; the tasks are {', '.join(t['name'] for t in tasks())}")


def check(name, checkout):
    task = task_named(name)
    folder = pathlib.Path(checkout).resolve() / "eval" / name
    result = {"task": name, "class": task["class"], "passed": 0, "checks": task["checks"], "failures": []}
    if not folder.is_dir():
        result["error"] = f"{folder} isn't there"
        return result
    with tempfile.TemporaryDirectory(prefix="lane-eval-") as scratch:
        try:
            run = subprocess.run(
                [NODE, "--test", "--test-reporter=tap", str(HERE / "checks" / f"{name}.test.mjs")],
                cwd=scratch, env={**os.environ, "EVAL_DIR": str(folder)},
                capture_output=True, text=True, timeout=TIMEOUT)
        except subprocess.TimeoutExpired:
            result["error"] = f"the checks took more than {TIMEOUT} seconds"
            return result
    passed = re.search(r"^# pass (\d+)$", run.stdout, re.M)
    result["passed"] = int(passed.group(1)) if passed else 0
    result["failures"] = re.findall(r"^not ok \d+ - (.+)$", run.stdout, re.M)
    # A lane's code that doesn't load fails the whole file as one test.
    if any(failure.endswith(".test.mjs") for failure in result["failures"]):
        why = re.search(r"^\s+(?:error: ['\"|-]*\s*)?(\w*Error\b.*)$", run.stdout, re.M)
        result["error"] = "the code doesn't load" + (f": {why.group(1).strip()[:300]}" if why else "")
        result["passed"] = 0
    return result


def generate_log(path):
    spec = importlib.util.spec_from_file_location("logs_gen", HERE / "logs_gen.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    lines, _ = module.generate()
    path.write_text("\n".join(lines) + "\n")


def sync(checkout):
    root = pathlib.Path(checkout).resolve() / "eval"
    root.mkdir(parents=True, exist_ok=True)
    (root / "README.md").write_text(README)
    for task in tasks():
        target = root / task["name"]
        shutil.rmtree(target, ignore_errors=True)
        shutil.copytree(HERE / "tasks" / task["name"], target)
        if task["name"] == "logs":
            generate_log(target / "service.log")
        print(f"wrote {target}")


def main(argv):
    if argv[:1] == ["tasks"] and len(argv) == 1:
        print(json.dumps(tasks(), indent=2))
    elif argv[:1] == ["check"] and len(argv) == 3:
        print(json.dumps(check(argv[1], argv[2]), indent=2))
    elif argv[:1] == ["sync"] and len(argv) == 2:
        sync(argv[1])
    else:
        sys.exit(__doc__.split("\n\n")[1])


if __name__ == "__main__":
    main(sys.argv[1:])

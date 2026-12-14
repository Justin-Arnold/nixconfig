"""Tests agy-paperclip.py against a fake agy.

python3 -I agy-paperclip-test.py path/to/agy-paperclip.py

The fake prints what each case gives it, in agy's own stream-json, and
writes down the arguments it got.
"""

import json
import os
import re
import subprocess
import sys
import tempfile

WRAPPER = sys.argv[1]
TMP = tempfile.mkdtemp()
FAKE = os.path.join(TMP, "agy")
ARGS = os.path.join(TMP, "args.json")
CASE = os.path.join(TMP, "case.json")

with open(FAKE, "w") as f:
    f.write(f"""#!{sys.executable}
import json, sys
case = json.load(open({CASE!r}))
json.dump({{"argv": sys.argv[1:], "stdin": sys.stdin.read() if not sys.stdin.isatty() else None}}, open({ARGS!r}, "w"))
for line in case["stdout"]:
    print(line if isinstance(line, str) else json.dumps(line), flush=True)
sys.stderr.write(case.get("stderr", ""))
sys.exit(case.get("code", 0))
""")
os.chmod(FAKE, 0o755)

failures = []


def check(name, ok, detail=""):
    print(("ok   " if ok else "FAIL ") + name + (f": {detail}" if detail and not ok else ""))
    if not ok:
        failures.append(name)


def run(argv, stdout, code=0, stderr=""):
    with open(CASE, "w") as f:
        json.dump({"stdout": stdout, "code": code, "stderr": stderr}, f)
    if os.path.exists(ARGS):
        os.remove(ARGS)
    env = {**os.environ, "AGY_PAPERCLIP_AGY": FAKE}
    proc = subprocess.run([sys.executable, "-I", WRAPPER, *argv], env=env, capture_output=True, text=True,
                          stdin=subprocess.PIPE)
    got = json.load(open(ARGS)) if os.path.exists(ARGS) else None
    lines = []
    for line in proc.stdout.splitlines():
        try:
            lines.append(json.loads(line))
        except ValueError:
            lines.append(line)
    return proc, got, lines


def step(index, state, step_type, **extra):
    return {"event": "step_update", "step_update": {"conversation_id": "c1", "step_index": index, "state": state,
                                                     "step_type": step_type, **extra}}


def result(status="SUCCESS", response="", usage=None, **extra):
    return {"event": "result", "result": {"conversation_id": "c1", "status": status, "response": response,
                                          "num_turns": 1, "usage": usage or {}, **extra}}


# The adapter's hello check: its flags, and "hello" back in a message.
proc, got, lines = run(
    ["--output-format", "stream-json", "--prompt", "Respond with hello.", "--model", "gemini-4-hydrogen-high",
     "--approval-mode", "yolo", "--sandbox=none"],
    [{"event": "init", "conversation_id": "c1", "init": {"cwd": "/w"}},
     step(0, "DONE", "user_input"),
     step(1, "ACTIVE", "agent_response", text_delta="hel"),
     step(1, "DONE", "agent_response", text_delta="lo\n",
          usage={"input_tokens": 100, "output_tokens": 5, "cache_read_tokens": 0}),
     result(response="hello\n", usage={"input_tokens": 100, "output_tokens": 5, "cache_read_tokens": 0})])
check("hello: exits 0", proc.returncode == 0, proc.stderr)
check("hello: agy's flags", got and got["argv"] == [
    "--output-format", "stream-json", "--model", "gemini-4-hydrogen-high", "--dangerously-skip-permissions",
    "--print=Respond with hello."], got and got["argv"])
check("hello: agy's stdin is closed", got and got["stdin"] == "", got)
check("hello: init with the session", lines[0] == {"type": "system", "subtype": "init", "session_id": "c1",
                                                   "model": "gemini-4-hydrogen-high"}, lines[0])
check("hello: one assistant message", [l for l in lines if l.get("type") == "message"] == [
    {"type": "message", "role": "assistant", "content": "hello"}], lines)
check("hello: result", lines[-1].get("type") == "result" and lines[-1]["status"] == "success"
      and lines[-1]["session_id"] == "c1" and lines[-1]["result"] == "hello\n", lines[-1])

# A resumed run with tools, and extra flags passed along.
proc, got, lines = run(
    ["--output-format", "stream-json", "--resume", "c1", "--model", "m", "--approval-mode", "yolo",
     "--sandbox=none", "--effort", "xhigh", "--prompt", "--- a prompt with a dash first"],
    [{"event": "init", "conversation_id": "c1", "init": {}},
     step(1, "DONE", "agent_response", usage={"input_tokens": 10, "output_tokens": 2, "cache_read_tokens": 0}),
     step(2, "ACTIVE", "tool", tool_name="run_command",
          tool_info={"name": "run_command", "parameters": {"CommandLine": "echo hi"}}),
     step(2, "DONE", "tool", tool_name="run_command",
          tool_info={"name": "run_command", "parameters": {"CommandLine": "echo hi"}, "output": "hi\n"}),
     step(3, "ERROR", "tool", tool_name="read_file",
          tool_info={"name": "read_file", "parameters": {"Path": "x"}, "error": "no such file"}),
     step(4, "ACTIVE", "agent_response", text_delta="Done"),
     step(4, "DONE", "agent_response", text_delta=".\n",
          usage={"input_tokens": 20, "output_tokens": 3, "cache_read_tokens": 900}),
     result(response="Done.\n", usage={"input_tokens": 30, "output_tokens": 5, "thinking_tokens": 2,
                                        "cache_read_tokens": 900, "total_tokens": 35})])
check("tools: exits 0", proc.returncode == 0, proc.stderr)
check("tools: resume and extras", got and got["argv"] == [
    "--output-format", "stream-json", "--conversation", "c1", "--model", "m", "--dangerously-skip-permissions",
    "--effort", "xhigh", "--print=--- a prompt with a dash first"], got and got["argv"])
calls = [l for l in lines if l.get("type") == "tool_call"]
check("tools: started and completed", [(c["subtype"], c["call_id"]) for c in calls] == [
    ("started", "step-2"), ("completed", "step-2"), ("started", "step-3"), ("completed", "step-3")], calls)
check("tools: arguments and output", calls and calls[0]["tool_call"] == {"run_command": {"args": {"CommandLine": "echo hi"}}}
      and calls[1]["tool_call"] == {"run_command": {"result": "hi\n"}} and "is_error" not in calls[1], calls)
check("tools: a failed tool is an error", len(calls) > 3 and calls[3].get("is_error") is True
      and calls[3]["tool_call"] == {"read_file": {"result": "no such file"}}, calls)
check("tools: usage only on the result", [l["type"] for l in lines if isinstance(l, dict) and "usage" in l] == ["result"],
      lines)
check("tools: usage in the adapter's names", lines[-1]["usage"] == {
    "input": 30, "input_tokens": 930, "cached_input_tokens": 900, "output_tokens": 5}, lines[-1]["usage"])
check("tools: only steps with text become messages", [l["content"] for l in lines if l.get("type") == "message"]
      == ["Done."], lines)

# A session agy no longer has: in words the adapter retries on.
proc, got, lines = run(
    ["--output-format", "stream-json", "--resume", "gone", "--prompt", "hi"],
    [result(status="ERROR", error='conversation "gone" not found', conversation_id="gone")],
    code=1, stderr='error: conversation "gone" not found\n')
check("lost session: exits 1", proc.returncode == 1)
check("lost session: the adapter's words",
      re.search(r"session\s+.*\s+not\s+found", lines[-1].get("error", "")) is not None, lines[-1])
check("lost session: agy's stderr passes through", "not found" in proc.stderr, proc.stderr)

# An error result while agy exits 0 still fails the run.
proc, got, lines = run(["--prompt", "hi"], [result(status="CANCELLED")])
check("error result: exits 1", proc.returncode == 1)
check("error result: says why", "CANCELLED" in lines[-1].get("error", ""), lines[-1])

# No login: agy says so on stderr and prints no result.
proc, got, lines = run(["--prompt", "hi"], [], code=1,
                       stderr="Error: authentication required. Run 'agy' to log in, then retry.\n")
check("no login: exits 1", proc.returncode == 1)
check("no login: an error line", lines and lines[-1].get("type") == "error", lines)
check("no login: the adapter sees it", "authentication required" in proc.stderr, proc.stderr)

# No prompt: straight to agy.
proc, got, lines = run(["--version"], ["1.5.21"])
check("version: passed as it is", got and got["argv"] == ["--version"] and lines == ["1.5.21"], (got, lines))

# No agy at all.
with open(CASE, "w") as f:
    json.dump({"stdout": []}, f)
proc = subprocess.run([sys.executable, "-I", WRAPPER, "--prompt", "hi"], capture_output=True, text=True,
                      env={**os.environ, "AGY_PAPERCLIP_AGY": os.path.join(TMP, "missing")})
check("no agy: exits 127 with an error line", proc.returncode == 127
      and json.loads(proc.stdout.splitlines()[-1])["type"] == "error", (proc.returncode, proc.stdout, proc.stderr))

# A flag missing its value.
proc, got, lines = run(["--prompt"], [])
check("missing value: exits 2", proc.returncode == 2 and got is None, proc.stderr)

if failures:
    print(f"\n{len(failures)} failed")
    sys.exit(1)
print("\nall passed")

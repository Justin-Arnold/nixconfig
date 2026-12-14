"""Antigravity's CLI (agy), run by Paperclip's Gemini adapter.

Paperclip 2026.1207 runs Antigravity only on its own runner, and there a
Google sign-in only works on the Paperclip host. Its Gemini adapter runs a
CLI over SSH like the other harness agents do, but Google turned Gemini CLI
off for personal plans in June 2026. So the Gemini adapter runs this in its
place: it takes the flags the adapter gives Gemini CLI, runs agy with its
own, and turns agy's events into the Gemini CLI lines the adapter reads.

It's installed as `gemini`, because the adapter only runs its hello check on
a command with that name. Anything without a prompt, like --version, goes to
agy as it is.
"""

import json
import os
import signal
import subprocess
import sys

AGY = os.environ.get("AGY_PAPERCLIP_AGY", "agy")


class Usage(Exception):
    pass


def translate(argv):
    """Gemini CLI's flags to agy's. Returns None when there's no prompt."""
    prompt = model = resume = None
    skip_permissions = sandbox = False
    rest = []
    i = 0
    while i < len(argv):
        arg = argv[i]
        name, eq, inline = arg.partition("=")

        def value():
            nonlocal i
            if eq:
                return inline
            i += 1
            if i >= len(argv):
                raise Usage(f"{name} needs a value")
            return argv[i]

        if name in ("--prompt", "-p"):
            prompt = value()
        elif name in ("--output-format", "-o"):
            value()  # always stream-json
        elif name in ("--resume", "-r"):
            resume = value()
        elif name in ("--model", "-m"):
            model = value()
        elif name == "--approval-mode":
            skip_permissions = value() == "yolo"
        elif name in ("--yolo", "-y"):
            skip_permissions = True
        elif name in ("--sandbox", "-s"):
            sandbox = not eq or inline not in ("none", "false")
        else:
            rest.append(arg)
        i += 1

    if prompt is None:
        return None
    # --print=, so a prompt that starts with a dash isn't read as a flag.
    args = [AGY, "--output-format", "stream-json"]
    if resume:
        args += ["--conversation", resume]
    if model and model != "auto":
        args += ["--model", model]
    if skip_permissions:
        args.append("--dangerously-skip-permissions")
    if sandbox:
        args.append("--sandbox")
    return args + rest + [f"--print={prompt}"]


def usage_of(raw):
    """agy's usage, in the names the adapter counts.

    agy's input_tokens leaves out cache reads, and its output_tokens already
    has the thinking in it.
    """
    raw = raw if isinstance(raw, dict) else {}
    fresh = raw.get("input_tokens") or 0
    cached = raw.get("cache_read_tokens") or 0
    return {
        "input": fresh,
        "input_tokens": fresh + cached,
        "cached_input_tokens": cached,
        "output_tokens": raw.get("output_tokens") or 0,
    }


class Translator:
    """agy's stream-json events in, Gemini CLI's out.

    Only the result carries usage: the adapter adds up every line that has
    some, and agy's result is already the sum of its steps.
    """

    def __init__(self, model):
        self.model = model
        self.session = None
        self.texts = {}
        self.tools_started = set()
        self.result = None

    def feed(self, line):
        try:
            event = json.loads(line)
        except ValueError:
            return [line.rstrip("\n")]
        if not isinstance(event, dict):
            return [line.rstrip("\n")]
        kind = event.get("event")
        if kind == "init":
            self.session = event.get("conversation_id") or self.session
            return [{"type": "system", "subtype": "init", "session_id": self.session, "model": self.model}]
        if kind == "step_update":
            return self.step(event.get("step_update") or {})
        if kind == "result":
            return [self.finish(event.get("result") or {})]
        return []

    def step(self, step):
        self.session = step.get("conversation_id") or self.session
        index = step.get("step_index")
        state = step.get("state")
        out = []
        if step.get("step_type") == "agent_response":
            self.texts[index] = self.texts.get(index, "") + (step.get("text_delta") or "")
            if state != "ACTIVE":
                text = self.texts.pop(index, "").strip()
                if text:
                    out.append({"type": "message", "role": "assistant", "content": text})
        elif step.get("step_type") == "tool":
            info = step.get("tool_info") or {}
            name = info.get("name") or step.get("tool_name") or "tool"
            call = f"step-{index}"
            if call not in self.tools_started:
                self.tools_started.add(call)
                out.append({"type": "tool_call", "subtype": "started", "call_id": call,
                            "tool_call": {name: {"args": info.get("parameters") or {}}}})
            if state != "ACTIVE":
                failed = state != "DONE" or bool(info.get("error"))
                result = info.get("output") if not failed else (info.get("error") or info.get("output") or state)
                done = {"type": "tool_call", "subtype": "completed", "call_id": call,
                        "tool_call": {name: {"result": result if result is not None else ""}}}
                if failed:
                    done["is_error"] = True
                out.append(done)
        return out

    def finish(self, result):
        self.session = result.get("conversation_id") or self.session
        ok = result.get("status") == "SUCCESS"
        out = {
            "type": "result",
            "status": "success" if ok else "error",
            "session_id": self.session,
            "result": result.get("response") or "",
            "usage": usage_of(result.get("usage")),
            "num_turns": result.get("num_turns"),
        }
        if not ok:
            error = result.get("error") or f"agy finished with status {result.get('status')}"
            # The adapter starts a new session when the old one is gone, if
            # it's told in its own words.
            if "not found" in error and "conversation" in error:
                error = f"session {self.session} not found: {error}"
            out["error"] = error
            out["agy_status"] = result.get("status")
        self.result = out
        return out


def emit(item):
    sys.stdout.write((item if isinstance(item, str) else json.dumps(item)) + "\n")
    sys.stdout.flush()


def main(argv):
    try:
        args = translate(argv)
    except Usage as e:
        print(f"agy-paperclip: {e}", file=sys.stderr)
        return 2
    if args is None:
        os.execvp(AGY, [AGY, *argv])

    model = args[args.index("--model") + 1] if "--model" in args else "antigravity"
    # stdin closed, so agy never waits on it.
    try:
        child = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, text=True)
    except OSError as e:
        emit({"type": "error", "message": f"can't run agy ({AGY}): {e.strerror}"})
        return 127
    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(sig, lambda s, _f: child.send_signal(s))

    translator = Translator(model)
    try:
        for line in child.stdout:
            if line.strip():
                for item in translator.feed(line):
                    emit(item)
    except BrokenPipeError:
        child.kill()
        child.wait()
        return 1
    code = child.wait()
    if code < 0:
        code = 128 - code

    if translator.result is None:
        emit({"type": "error", "message": f"agy exited with code {code} and no result"})
        return code or 1
    if translator.result["status"] != "success":
        return code or 1
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

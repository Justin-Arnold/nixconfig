#!/usr/bin/env python3
"""Tests gateway.py as systemd starts it, against a fake vault service.

The fake listens on a Unix socket, records each request and answers from a
table, so the test sees exactly what the gateway forwards, and what Home
Assistant gets back.

usage: test.py <gateway.py>
"""
import http.client
import json
import os
import pathlib
import socket
import subprocess
import sys
import tempfile
import threading
import time

GATEWAY = pathlib.Path(sys.argv[1])
TMP = pathlib.Path(tempfile.mkdtemp())
SOCK = TMP / "notes.sock"
CREDS = TMP / "creds"
CREDS.mkdir()
KEY = "k" * 40
(CREDS / "ha").write_text(KEY + "\n")
(CREDS / "desk").write_text("d" * 40)
requests = []
failures = []


def check(what, ok):
    print(("ok   " if ok else "FAIL ") + what)
    if not ok:
        failures.append(what)


def fake_service():
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(str(SOCK))
    srv.listen(8)
    while True:
        conn, _ = srv.accept()
        data = b""
        while chunk := conn.recv(65536):
            data += chunk
        req = json.loads(data)
        requests.append(req)
        if req["args"].get("list") == "hardware":
            reply = {"ok": False, "error": "There's no hardware list. Your list is Shopping."}
        else:
            reply = {"ok": True, "result": {"status": "added", "message": "Added Milk to the Shopping list."}}
        conn.sendall(json.dumps(reply).encode() + b"\n")
        conn.close()


threading.Thread(target=fake_service, daemon=True).start()
while not SOCK.exists():
    time.sleep(0.01)

probe = socket.socket()
probe.bind(("127.0.0.1", 0))
PORT = probe.getsockname()[1]
probe.close()
env = {"PATH": os.environ.get("PATH", ""), "LISTS_LISTEN": f"127.0.0.1:{PORT}", "NOTES_SOCKET": str(SOCK),
       "LISTS_CLIENTS": "ha,desk", "CREDENTIALS_DIRECTORY": str(CREDS)}
proc = subprocess.Popen([sys.executable, "-I", str(GATEWAY)], env=env, stderr=subprocess.PIPE, text=True)


def request(method, path, body=None, key=KEY, raw=None):
    for _ in range(200):
        try:
            conn = http.client.HTTPConnection("127.0.0.1", PORT, timeout=10)
            headers = {"Content-Type": "application/json"}
            if key:
                headers["Authorization"] = f"Bearer {key}"
            data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
            conn.request(method, path, body=data, headers=headers)
            resp = conn.getresponse()
            return resp.status, json.loads(resp.read() or b"{}")
        except ConnectionRefusedError:
            time.sleep(0.05)
    raise SystemExit("the gateway never started")


status, body = request("GET", "/health", key=None)
check("/health answers without a key", status == 200 and body == {"ok": True})
status, body = request("POST", "/v1/add_to_list", {"list": "shopping", "item": "milk"})
check("an add is forwarded with the client it's for", status == 200 and requests[-1] == {
    "op": "add_to_list", "args": {"list": "shopping", "item": "milk", "via": "ha"}})
check("  ...and the sentence to say comes back", body["ok"] is True and body["say"] == "Added Milk to the Shopping list."
      and body["result"]["status"] == "added")
request("POST", "/v1/read_list", {"list": "shopping"}, key="d" * 40)
check("each key is its own client", requests[-1]["args"]["via"] == "desk")
request("POST", "/v1/lists", {"list": "", "item": " ", "name": None})
check("empty arguments, as Home Assistant sends unfilled slots, are left out", requests[-1] == {
    "op": "lists", "args": {"via": "ha"}})
count = len(requests)
for what, key in [("no key", None), ("a wrong key", "x" * 40), ("a key's prefix", KEY[:-1])]:
    status, body = request("POST", "/v1/add_to_list", {"list": "shopping", "item": "milk"}, key=key)
    check(f"{what} is 401", status == 401 and body["ok"] is False)
check("  ...and reaches nothing", len(requests) == count)
status, body = request("POST", "/v1/list_notes", {})
check("an operation that isn't a list one is 404", status == 404 and len(requests) == count)
status, body = request("POST", "/v1/add_to_list", {"list": "shopping", "item": "milk", "via": "monitor"})
check("a client can't say who it's for", status == 200 and body["ok"] is False and "via" in body["say"]
      and len(requests) == count)
status, body = request("POST", "/v1/add_to_list", {"list": "shopping", "item": {"x": 1}})
check("an argument that isn't text is refused", body["ok"] is False and len(requests) == count)
status, body = request("POST", "/v1/add_to_list", raw=b"not json")
check("a body that isn't JSON is refused, with something to say", status == 200 and body["say"] == "The request wasn't JSON.")
status, body = request("POST", "/v1/add_to_list", raw=b"x" * 20_000)
check("a body that's too big is refused", status == 413)
status, body = request("POST", "/v1/add_to_list", {"list": "hardware", "item": "nails"})
check("the vault's refusal is 200, so Home Assistant says it", status == 200 and body["ok"] is False
      and body["say"] == "There's no hardware list. Your list is Shopping.")
request("POST", "/v1/add_to_list", {"list": "shopping", "items": ["milk", "eggs"]})
check("several items are passed on as a list", requests[-1]["args"] == {"list": "shopping", "items": ["milk", "eggs"],
                                                                         "via": "ha"})
status, body = request("POST", "/v1/add_to_list", {"list": "shopping", "items": "milk"})
check("items that aren't a list are refused", body["ok"] is False and "list" in body["say"])
request("POST", "/v1/find_recipe", {"query": "tacos"})
check("find_recipe is passed on", requests[-1] == {"op": "find_recipe", "args": {"query": "tacos", "via": "ha"}})
status, body = request("POST", "/v1/create_list", {"name": "Christmas ideas", "aliases": ["xmas"]})
check("create_list passes its aliases on", requests[-1]["args"] == {"name": "Christmas ideas", "aliases": ["xmas"],
                                                                     "via": "ha"})
request("POST", "/v1/create_list", {"name": "Christmas shopping", "sections": ["Mom", "Theo"],
                                    "items": ["pick out a gift for Mom"], "separate": True})
check("  ...and its sections, items and separate", requests[-1]["args"] == {
    "name": "Christmas shopping", "sections": ["Mom", "Theo"], "items": ["pick out a gift for Mom"], "separate": True,
    "via": "ha"})
request("POST", "/v1/tick_off_list", {"list": "shopping", "items": ["whiskey"], "dropped": "true",
                                      "with_items": False})
check("a flag given as text is true or false, and a false one is left out", requests[-1]["args"] == {
    "list": "shopping", "items": ["whiskey"], "dropped": True, "via": "ha"})
count = len(requests)
status, body = request("POST", "/v1/archive_list", {"list": "christmas", "with_items": "maybe"})
check("  ...and anything else is refused", body["ok"] is False and "true or false" in body["say"]
      and len(requests) == count)
for op, args in [("rename_on_list", {"list": "christmas", "old": "mob", "new": "mom"}),
                 ("move_on_list", {"list": "christmas", "item": "scarf", "to_section": "Theo", "to_list": "ideas"}),
                 ("archive_list", {"list": "christmas", "with_items": True})]:
    request("POST", f"/v1/{op}", args)
    check(f"{op} is passed on", requests[-1] == {"op": op, "args": {**args, "via": "ha"}})
for op, args in [("add_recipe_to_list", {"recipe": "chowder", "servings": "8"}),
                 ("note_recipe_change", {"recipe": "fried rice", "change": "needs more basil", "ingredient": "basil",
                                         "amount": "more"}),
                 ("settle_recipe_change", {"recipe": "fried rice", "verdict": "kept", "change": "basil"}),
                 ("print_recipe", {"recipe": "fried rice", "scale": "2", "clean": True})]:
    request("POST", f"/v1/{op}", args)
    check(f"{op} is passed on", requests[-1] == {"op": op, "args": {**args, "via": "ha"}})
request("POST", "/v1/print_recipe", {"recipe": "chowder", "servings": 6, "clean": "false"})
check("  ...a number as text, and clean false left out", requests[-1]["args"] == {"recipe": "chowder", "servings": "6",
                                                                                 "via": "ha"})
status, body = request("POST", "/v1/rename_on_list", {"list": "christmas", "item": "x"})
check("an argument an operation doesn't take is refused", body["ok"] is False and "doesn't take item" in body["say"])

proc.terminate()
log = proc.communicate(timeout=10)[1]
check("the log has the client, operation and outcome", "client=ha op=add_to_list ok status=added" in log
      and "op=add_to_list status=401" in log)
check("  ...never an item, a list's name or a key", "milk" not in log.lower() and "shopping" not in log.lower()
      and "nails" not in log and KEY not in log)

(CREDS / "short").write_text("tooshort")
bad = subprocess.run([sys.executable, "-I", str(GATEWAY)], env={**env, "LISTS_CLIENTS": "short"},
                     capture_output=True, text=True, timeout=10)
check("a short key keeps it from starting", bad.returncode != 0 and "too short" in bad.stderr)

if failures:
    sys.exit(f"{len(failures)} check(s) failed")
print("all checks passed")

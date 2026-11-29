#!/usr/bin/env python3
"""lists-gateway: Home Assistant's way to Justin's lists in the vault.

When a sentence like "add milk to the shopping list" matches, Home
Assistant's voice assistant calls this with rest_command and speaks the
`say` that comes back. Each request is one of the vault service's list
operations (hosts/agents/notes/notes.py, "Lists"), forwarded over its Unix
socket. The service knows this caller from the socket and lets it use those
operations and nothing else, so no key here can read or change any other
note. Every change names the client it was for (via), from the key it came
with.

  POST /v1/<op>  a JSON object with the operation's arguments, and
                 Authorization: Bearer <the client's key>
  GET  /health   whether the gateway is up (it doesn't ask the vault)

The operations are lists; read_list (list, item); add_to_list (list,
item or items, section); tick_off_list (the same, and dropped, with_items);
create_list (name, aliases, sections, items, separate), which adds to the
list when it exists; rename_on_list (list, old, new); move_on_list (list,
item, to_section, to_list); archive_list (list, with_items); and find_recipe
(query): a recipe's ingredients, for "add what I need for tacos".

Then Justin's recipes: add_recipe_to_list (recipe, servings or scale, list),
a recipe's ingredients onto a list in one go; note_recipe_change (recipe,
change, ingredient, amount), something to try next time; settle_recipe_change
(recipe, verdict, change), once he's cooked it: kept puts it into the recipe,
dropped doesn't; and print_recipe (recipe, servings or scale, clean). They
change a recipe only in its Changes section and, for a kept try, its
Ingredients. It can read and change nothing else. A refusal is still 200, with ok false and say giving the
reason (or a question to ask, like "Which list: ...?"), so Home Assistant
speaks it. A missing or wrong key is 401, and an unknown path 404.

It logs one line per request: the client, the operation and the outcome,
never an item or a list's name.

Environment: LISTS_LISTEN (host:port), NOTES_SOCKET, LISTS_CLIENTS (the
clients' names, comma-separated), and CREDENTIALS_DIRECTORY with a file per
client holding its key.
"""
import hmac
import json
import os
import pathlib
import re
import socket
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

SOCKET = os.environ.get("NOTES_SOCKET", "/run/notes/notes.sock")
ARGS = {
    "lists": set(),
    "read_list": {"list", "item"},
    "add_to_list": {"list", "item", "items", "section"},
    "tick_off_list": {"list", "item", "items", "section", "dropped", "with_items"},
    "create_list": {"name", "aliases", "sections", "items", "separate"},
    "rename_on_list": {"list", "old", "new"},
    "move_on_list": {"list", "item", "to_section", "to_list"},
    "archive_list": {"list", "with_items"},
    "find_recipe": {"query"},
    "add_recipe_to_list": {"recipe", "servings", "scale", "list"},
    "note_recipe_change": {"recipe", "change", "ingredient", "amount"},
    "settle_recipe_change": {"recipe", "verdict", "change"},
    "print_recipe": {"recipe", "servings", "scale", "clean"},
}
LISTS = {"aliases", "items", "sections"}
# True or false. Home Assistant's templates can give these as text; false is left out like an empty slot.
FLAGS = {"dropped", "with_items", "separate", "clean"}
MAX_BODY = 16_384
MAX_REPLY = 2_000_000
DEADLINE = 20


def load_keys():
    creds = pathlib.Path(os.environ.get("CREDENTIALS_DIRECTORY", "/nonexistent"))
    keys = {}
    for client in (c.strip() for c in os.environ.get("LISTS_CLIENTS", "").split(",")):
        if not client:
            continue
        if not re.fullmatch(r"[a-z0-9-]{1,32}", client):
            raise SystemExit(f"lists-gateway: {client!r} isn't a client name")
        try:
            key = (creds / client).read_text().strip()
        except OSError as err:
            raise SystemExit(f"lists-gateway: no key for {client}: {err}") from None
        if len(key) < 32 or not re.fullmatch(r"[!-~]+", key):
            raise SystemExit(f"lists-gateway: {client}'s key is too short or has spaces in it")
        keys[client] = key.encode()
    if not keys:
        raise SystemExit("lists-gateway: no clients (LISTS_CLIENTS)")
    return keys


def client_of(header, keys):
    """The client whose key the Authorization header carries, or None. Every key is compared, in constant time."""
    m = re.fullmatch(r"Bearer ([!-~]{1,512})", (header or "").strip())
    given = m.group(1).encode() if m else b""
    found = None
    for client, key in keys.items():
        if hmac.compare_digest(given, key):
            found = client
    return found if m else None


def arguments(op, body):
    """The operation's arguments from the request body; ValueError with a sentence to say otherwise. Empty ones
    are left out: Home Assistant's automation sends every slot, and a sentence fills only some."""
    if not isinstance(body, dict):
        raise ValueError("The request wasn't a JSON object.")
    body = {k: v for k, v in body.items() if v is not None and not (isinstance(v, str) and not v.strip())}
    extra = set(body) - ARGS[op]
    if extra:
        raise ValueError(f"{op} doesn't take {', '.join(sorted(extra))}.")
    args = {}
    for key, value in body.items():
        if key in FLAGS:
            if isinstance(value, str) and value.strip().lower() in ("true", "false"):
                value = value.strip().lower() == "true"
            if not isinstance(value, bool):
                raise ValueError(f"{key} is true or false.")
            if value:
                args[key] = True
        elif key in LISTS:
            if not isinstance(value, list) or not all(isinstance(v, (str, int, float)) for v in value):
                raise ValueError(f"{key} is a list of names.")
            args[key] = [str(v) for v in value]
        elif value is None:
            continue
        elif isinstance(value, (str, int, float)) and not isinstance(value, bool):
            args[key] = str(value)
        else:
            raise ValueError(f"{key} is text.")
    return args


def ask(op, args):
    """The vault service's reply to one request: {"ok": true, "result": ...} or {"ok": false, "error": ...}."""
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(DEADLINE)
            s.connect(SOCKET)
            s.sendall(json.dumps({"op": op, "args": args}, ensure_ascii=False).encode("utf-8") + b"\n")
            s.shutdown(socket.SHUT_WR)
            data = b""
            while len(data) <= MAX_REPLY:
                chunk = s.recv(65536)
                if not chunk:
                    break
                data += chunk
        reply = json.loads(data.decode("utf-8"))
    except (OSError, socket.timeout, ValueError) as err:
        print(f"lists-gateway: the vault service: {type(err).__name__}: {err}", file=sys.stderr)
        return {"ok": False, "error": "I couldn't reach your lists just now."}
    return reply if isinstance(reply, dict) else {"ok": False, "error": "The vault gave an answer I couldn't read."}


class Handler(BaseHTTPRequestHandler):
    server_version = "lists-gateway"
    sys_version = ""
    timeout = 15
    keys = {}

    def log_message(self, *_):
        pass

    def log(self, client, op, outcome):
        print(f"lists-gateway: client={client or '-'} op={op or '-'} {outcome}", file=sys.stderr)

    def answer(self, status, body):
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/health":
            self.answer(200, {"ok": True})
        else:
            self.answer(404, {"ok": False, "say": "There's nothing here."})

    def do_POST(self):
        m = re.fullmatch(r"/v1/([a-z_]{1,32})", self.path)
        op = m.group(1) if m and m.group(1) in ARGS else None
        if not op:
            self.log(None, None, "status=404")
            return self.answer(404, {"ok": False, "say": "The lists gateway doesn't know that request."})
        client = client_of(self.headers.get("Authorization"), self.keys)
        if not client:
            self.log(None, op, "status=401")
            return self.answer(401, {"ok": False, "say": "The lists gateway didn't recognize that key."})
        try:
            length = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            length = -1
        if not 0 <= length <= MAX_BODY:
            self.log(client, op, "status=413")
            return self.answer(413, {"ok": False, "say": "That request was too big."})
        raw = self.rfile.read(length) if length else b"{}"
        try:
            args = arguments(op, json.loads(raw.decode("utf-8")))
        except ValueError as err:
            message = str(err) if not isinstance(err, json.JSONDecodeError) else "The request wasn't JSON."
            self.log(client, op, "refused=request")
            return self.answer(200, {"ok": False, "say": message})
        reply = ask(op, {**args, "via": client})
        if reply.get("ok"):
            result = reply.get("result") or {}
            self.log(client, op, f"ok status={result.get('status', '-')}")
            return self.answer(200, {"ok": True, "say": result.get("message", "Done."), "result": result})
        self.log(client, op, "refused=vault")
        return self.answer(200, {"ok": False, "say": reply.get("error") or "Your lists refused that."})


def main():
    Handler.keys = load_keys()
    host, _, port = os.environ.get("LISTS_LISTEN", "127.0.0.1:8650").rpartition(":")
    server = ThreadingHTTPServer((host or "127.0.0.1", int(port)), Handler)
    server.daemon_threads = True
    print(f"lists-gateway: listening on {host}:{server.server_port} for {', '.join(Handler.keys)}", file=sys.stderr)
    server.serve_forever()


if __name__ == "__main__":
    main()

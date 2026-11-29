#!/usr/bin/env python3
"""Tests print.py: the page it lays out, the PDF it renders, and the service as systemd starts it.

lp is a stand-in that keeps the PDF it's handed and answers like CUPS, so
nothing is printed; WeasyPrint renders with no network.

usage: test.py <print.py>
"""
import importlib.util
import json
import os
import pathlib
import socket
import subprocess
import sys
import tempfile
import time

PRINT = pathlib.Path(sys.argv[1])
TMP = pathlib.Path(tempfile.mkdtemp())
failures = []


def check(what, ok):
    print(("ok   " if ok else "FAIL ") + what)
    if not ok:
        failures.append(what)


spec = importlib.util.spec_from_file_location("recipe_print", PRINT)
rp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rp)

CARD = {
    "title": "Garlic Noodles", "servings": 8, "base_servings": 4, "factor": 2, "time": "25 min",
    "printed": "2026-11-28", "clean": False,
    "ingredients": [
        {"group": None, "name": "noodles", "amount": "2 lb", "was": None, "added": False},
        {"group": None, "name": "garlic", "amount": "20 cloves", "was": "16 cloves", "added": False},
        {"group": None, "name": "lime juice", "amount": "2 tbsp", "was": None, "added": True},
        {"group": "Topping", "name": "scallions", "amount": "4", "was": None, "added": False},
    ],
    "prep": [{"name": "Garlic", "items": ["mince the garlic"]}, {"name": None, "items": ["chop the scallions"]}],
    "steps": [{"text": "Boil the noodles.", "sub": []},
              {"text": "Cook the garlic in the butter till **golden**.", "sub": ["low heat"]}],
    "trying": ["garlic 8 cloves → 10 cloves. Needs more garlic.", "add lime juice - 1 tbsp"],
    "notes": ["Good cold too."],
}

page = rp.page(CARD)
check("the page has the title, servings with the scale, and time", "<h1>Garlic Noodles</h1>" in page
      and "8 servings (×2)" in page and "25 min" in page and "Printed 2026-11-28" in page)
check("  ...what's being tried, each to keep or drop", page.count("keep</td>") == 2 and "Trying this time" in page)
check("  ...the ingredients, a box each, with what a try changed marked",
      page.count('<td class="tick">') == 4 and "was 16 cloves" in page and '<span class="was">new</span>' in page
      and "<h3>Topping</h3>" in page)
check("  ...the prep as bowls, and the bowls' names bold in the steps", page.count('class="bowl"') == 2
      and "Cook the <strong>garlic</strong> in the butter till <strong>golden</strong>." in page)
check("  ...and lines headed Changes, with Cooked", "<h2>Changes</h2>" in page and 'class="cooked"' in page
      and page.count('class="line"') == 6)
clean = rp.page({**CARD, "clean": True})
check("a clean page has no tries, and its lines are Your notes", "Trying this time" not in clean
      and "<h2>Your notes</h2>" in clean and 'class="cooked"' not in clean)
side = rp.page(CARD, "side", 4)
check("the lines can go under the prep instead", side.index('class="log"') < side.index('class="steps"')
      and side.count('class="line"') == 4)
evil = rp.page({**CARD, "title": "<script>x</script>", "steps": [{"text": '<img src="http://x/y">', "sub": []}]})
check("what's in the card is escaped", "<script>" not in evil and "<img" not in evil and "&lt;img" in evil)
for bad, why in [({**CARD, "title": ""}, "empty"), ({**CARD, "factor": "2"}, "number"),
                 ({**CARD, "ingredients": "x"}, "list"), ([], "object"),
                 ({**CARD, "steps": [{"text": "x" * 2000}]}, "too long")]:
    try:
        rp.checked(bad)
        check(f"a bad card is refused ({why})", False)
    except rp.Bad as err:
        check(f"a bad card is refused ({why})", why in str(err))
try:
    rp.fetcher("http://example.com/x.png")
    check("WeasyPrint can't fetch anything but the style sheet", False)
except ValueError:
    check("WeasyPrint can't fetch anything but the style sheet", rp.fetcher(rp.STYLE.as_uri())["mime_type"] == "text/css")

pdf = TMP / "card.pdf"
pages = rp.render(CARD, pdf)
text = subprocess.run(["pdftotext", "-layout", str(pdf), "-"], capture_output=True, text=True).stdout
check("a card renders as one page", pages == 1 and pdf.read_bytes().startswith(b"%PDF"))
check("  ...with its text", all(x in text for x in ("Garlic Noodles", "TRYING THIS TIME", "20 cloves", "Boil the noodles",
                                                    "CHANGES", "→")))
long = {**CARD, "steps": [{"text": f"Step {n}: " + "stir and taste as you go, " * 6, "sub": []} for n in range(30)]}
check("a long recipe goes on to a second page", rp.render(long, TMP / "long.pdf") > 1)

# The service, with lp standing in for CUPS.
BIN = TMP / "bin"
BIN.mkdir()
(BIN / "lp").write_text(f"""#!/bin/sh
echo "$@" > {TMP}/lp-args
for last in "$@"; do :; done
[ -e {TMP}/printer-off ] && {{ echo "lp: Unable to connect" >&2; exit 1; }}
cp "$last" {TMP}/printed.pdf
echo "request id is kitchen-7 (1 file(s))"
""")
(BIN / "lp").chmod(0o755)
SOCK = TMP / "print.sock"
env = {**os.environ, "PATH": f"{BIN}:{os.environ.get('PATH', '')}", "PRINT_LISTEN": str(SOCK), "PRINT_QUEUE": "kitchen"}
proc = subprocess.Popen([sys.executable, "-I", str(PRINT)], env=env)


def send(card, raw=None):
    for _ in range(200):
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
                s.connect(str(SOCK))
                s.sendall(raw if raw is not None else json.dumps(card).encode() + b"\n")
                s.shutdown(socket.SHUT_WR)
                data = b""
                while chunk := s.recv(65536):
                    data += chunk
            return json.loads(data)
        except (ConnectionRefusedError, FileNotFoundError):
            time.sleep(0.05)
    raise SystemExit("the service never started")


reply = send(CARD)
check("the service prints a card and says which job", reply == {"ok": True, "job": "kitchen-7", "pages": 1})
args = (TMP / "lp-args").read_text()
check("  ...on the queue, on Letter, with the recipe's name", "-d kitchen" in args and "media=Letter" in args
      and "Recipe: Garlic Noodles" in args and (TMP / "printed.pdf").read_bytes().startswith(b"%PDF"))
check("a card that isn't JSON is refused", send(None, raw=b"nope\n") == {"ok": False, "error": "the card isn't JSON"})
check("  ...and so is a bad one", send({**CARD, "title": ""})["ok"] is False)
(TMP / "printer-off").touch()
check("when lp fails, it says so", send(CARD) == {"ok": False, "error": "The printer didn't take it. Is it on?"})
proc.terminate()
proc.wait()

if failures:
    sys.exit(f"{len(failures)} check(s) failed")
print("all checks passed")

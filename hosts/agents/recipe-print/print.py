#!/usr/bin/env python3
"""recipe-print: prints Justin's recipes on the kitchen printer.

The vault service (../notes/notes.py, "Recipes") hands it one recipe as JSON
on its Unix socket, already scaled and with what's being tried put in; it gets
nothing else from the vault. This lays the recipe out as a page to cook from
(print.css), renders it to PDF with WeasyPrint, and sends that to CUPS with
lp. It answers {"ok": true, "job": ..., "pages": n} or {"ok": false, "error": ...}.

The page, top to bottom: the title, servings (and the scale) and time; a box
of what's being tried this time, each with keep and drop to tick; the
ingredients, with a box to tick each, beside the prep as one bordered box per
bowl; the steps, with the bowls' names in bold; the recipe's own notes; and
ruled lines to write down how it went, at the bottom or under the prep,
whichever fits the page. A clean card (given to someone) has no tries, and
its lines are headed Your notes.

WeasyPrint fetches nothing but print.css, from this folder; the service has no
network either.

  print.py                     serve on the socket systemd passes (or PRINT_LISTEN)
  print.py render CARD OUT     lay a card (JSON) out as OUT (.pdf, or .html), and print nothing

Environment: PRINT_QUEUE (the CUPS queue), PRINT_LISTEN (a socket path, only
when systemd doesn't pass one), CUPS_SERVER (CUPS's socket, for lp).
"""
import html
import json
import os
import pathlib
import re
import socket
import subprocess
import sys
import tempfile

HERE = pathlib.Path(__file__).resolve().parent
STYLE = HERE / "print.css"
QUEUE = os.environ.get("PRINT_QUEUE", "kitchen")
MAX_CARD = 262_144
MAX_TEXT = 1_000
MAX_ROWS = 120
DEADLINE = 60


class Bad(Exception):
    """A card this service won't print, with the reason."""


def text(value, name, empty=True):
    if value is None and empty:
        return ""
    if not isinstance(value, (str, int, float)) or isinstance(value, bool):
        raise Bad(f"{name} is text")
    value = " ".join(str(value).split())
    if len(value) > MAX_TEXT:
        raise Bad(f"{name} is too long")
    if not value and not empty:
        raise Bad(f"{name} can't be empty")
    return value


def rows(value, name):
    if value is None:
        return []
    if not isinstance(value, list) or len(value) > MAX_ROWS:
        raise Bad(f"{name} is a list of at most {MAX_ROWS}")
    return value


def checked(card):
    """The card's fields, checked and cleaned; Bad otherwise."""
    if not isinstance(card, dict):
        raise Bad("the card is an object")
    out = {"title": text(card.get("title"), "title", empty=False), "time": text(card.get("time"), "time"),
           "printed": text(card.get("printed"), "printed"), "clean": card.get("clean") is True}
    servings, factor = card.get("servings"), card.get("factor", 1)
    out["servings"] = text(servings, "servings") if servings is not None else ""
    if not isinstance(factor, (int, float)) or isinstance(factor, bool) or not 0 < factor <= 100:
        raise Bad("factor is a number")
    out["factor"] = factor
    out["ingredients"] = []
    for i in rows(card.get("ingredients"), "ingredients"):
        if not isinstance(i, dict):
            raise Bad("each ingredient is an object")
        out["ingredients"].append({"group": text(i.get("group"), "group"), "name": text(i.get("name"), "name"),
                                   "amount": text(i.get("amount"), "amount"), "was": text(i.get("was"), "was"),
                                   "added": i.get("added") is True})
    out["prep"] = []
    for g in rows(card.get("prep"), "prep"):
        if not isinstance(g, dict):
            raise Bad("each prep group is an object")
        out["prep"].append({"name": text(g.get("name"), "prep group"),
                            "items": [text(x, "prep item") for x in rows(g.get("items"), "prep items")]})
    out["steps"] = []
    for s in rows(card.get("steps"), "steps"):
        if not isinstance(s, dict):
            raise Bad("each step is an object")
        out["steps"].append({"text": text(s.get("text"), "step"),
                             "sub": [text(x, "step") for x in rows(s.get("sub"), "step's parts")]})
    out["trying"] = [] if out["clean"] else [text(x, "try") for x in rows(card.get("trying"), "trying")]
    out["notes"] = [text(x, "note") for x in rows(card.get("notes"), "notes")]
    return out


def inline(value, bowls=()):
    """Escaped text, with Markdown's **bold** and *italic*, wiki links as their text, and the bowls' names bold."""
    value = re.sub(r"\[\[([^\]|]*\|)?([^\]]*)\]\]", r"\2", value)
    out = html.escape(value, quote=False)
    out = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", out)
    out = re.sub(r"(?<![*\w])\*(?!\s)(.+?)(?<!\s)\*(?![*\w])", r"<em>\1</em>", out)
    for name in sorted({b for b in bowls if b}, key=len, reverse=True):
        out = re.sub(rf"(?<![\w>])({re.escape(html.escape(name, quote=False))})(?![\w<])",
                     r"<strong>\1</strong>", out, flags=re.I)
    return out


def number(value):
    return f"{value:g}" if isinstance(value, float) else str(value)


def page(card, log="bottom", lines=6):
    """The card as one HTML page, with lines to write on at the bottom or beside the ingredients, under the
    prep (log="side")."""
    c = checked(card)
    e = lambda v: html.escape(v, quote=False)  # noqa: E731
    meta = []
    if c["servings"]:
        scale = f" (×{number(round(c['factor'], 2))})" if abs(c["factor"] - 1) > 1e-9 else ""
        meta.append(f"{e(c['servings'])} servings{e(scale)}")
    elif abs(c["factor"] - 1) > 1e-9:
        meta.append(f"×{number(round(c['factor'], 2))}")
    if c["time"]:
        meta.append(e(c["time"]))
    if c["printed"]:
        meta.append(f"Printed {e(c['printed'])}")
    parts = [f'<header><h1>{e(c["title"])}</h1>'
             + (f'<p class="meta">{"".join(f"<span>{m}</span>" for m in meta)}</p>' if meta else "") + "</header>"]
    box = '<td class="tick"><span class="box"></span></td>'
    if c["trying"]:
        parts.append('<section class="trying"><h2>Trying this time</h2><table>'
                     + "".join(f'<tr><td class="what">{inline(t)}</td><td class="verdict"><span class="box"></span>'
                               'keep</td><td class="verdict"><span class="box"></span>drop</td></tr>'
                               for t in c["trying"]) + "</table></section>")
    bowls = [g["name"] for g in c["prep"] if g["name"]]
    ingredients, group = [], None
    for n, i in enumerate(c["ingredients"]):
        if n == 0 or i["group"] != group:
            if n:
                ingredients.append("</table>")
            ingredients.append((f"<h3>{e(i['group'])}</h3>" if i["group"] else "") + "<table>")
            group = i["group"]
        mark = ' <span class="tried">*</span>' if i["was"] or i["added"] else ""
        note = f'<span class="was">was {e(i["was"])}</span>' if i["was"] else \
            '<span class="was">new</span>' if i["added"] else ""
        ingredients.append(f'<tr>{box}<td class="name">{inline(i["name"])}</td>'
                           f'<td class="amount">{e(i["amount"])}{mark}{note}</td></tr>')
    if ingredients:
        ingredients.append("</table>")
    heading = "Your notes" if c["clean"] else "Changes"
    cooked = "" if c["clean"] else '<p class="cooked">Cooked <span class="blank"></span></p>'
    written = f'<section class="log"><h2>{heading}</h2>{cooked}' + '<div class="line"></div>' * lines + "</section>"
    columns = [f'<section class="ingredients"><h2>Ingredients</h2>{"".join(ingredients)}</section>']
    side = ""
    if c["prep"]:
        side = '<h2>Prep</h2>' + "".join(f'<div class="bowl">' + (f"<h3>{e(g['name'])}</h3>" if g["name"] else "")
                                         + "<ul>" + "".join(f"<li>{inline(x)}</li>" for x in g["items"])
                                         + "</ul></div>" for g in c["prep"])
    if log == "side":
        side += written
    if side:
        columns.append(f'<section class="prep">{side}</section>')
    parts.append(f'<div class="columns{" one" if len(columns) == 1 else ""}">{"".join(columns)}</div>')
    if c["steps"]:
        parts.append('<section class="steps"><h2>Steps</h2><ol>'
                     + "".join(f"<li>{inline(s['text'], bowls)}"
                               + ("<ul>" + "".join(f"<li>{inline(x, bowls)}</li>" for x in s["sub"]) + "</ul>"
                                  if s["sub"] else "") + "</li>" for s in c["steps"]) + "</ol></section>")
    if c["notes"]:
        parts.append('<section class="notes"><h2>Notes</h2><ul>'
                     + "".join(f"<li>{inline(n)}</li>" for n in c["notes"]) + "</ul></section>")
    if log != "side":
        parts.append(written)
    return ('<!doctype html><html lang="en"><head><meta charset="utf-8">'
            f'<title>{e(c["title"])}</title><link rel="stylesheet" href="print.css"></head>'
            f'<body>{"".join(parts)}</body></html>')


def fetcher(url, timeout=10, ssl_context=None):
    """WeasyPrint's fetcher: print.css and nothing else."""
    if url != STYLE.as_uri():
        raise ValueError(f"recipe-print fetches nothing but its style sheet, not {url[:80]}")
    return {"string": STYLE.read_bytes(), "mime_type": "text/css", "encoding": "utf-8"}


# The layouts tried, in turn, for one that fits on a page: the lines to write on at the bottom, then under the
# prep, then fewer at the bottom. When none fits, it's the first, on two pages.
LAYOUTS = [("bottom", 6), ("side", 6), ("side", 4), ("bottom", 3), ("side", 2)]


def render(card, out):
    """Writes the card as a PDF at out; how many pages it came to."""
    import weasyprint  # here, so the tests can check pages without it

    checked(card)
    docs = []
    for log, lines in LAYOUTS:
        doc = weasyprint.HTML(string=page(card, log, lines), base_url=str(HERE) + "/", url_fetcher=fetcher).render()
        docs.append(doc)
        if len(doc.pages) == 1:
            break
    doc = docs[-1] if len(docs[-1].pages) == 1 else docs[0]
    doc.write_pdf(out)
    return len(doc.pages)


def send(card):
    """Renders the card and hands it to CUPS: the job and its pages."""
    with tempfile.TemporaryDirectory() as tmp:
        pdf = pathlib.Path(tmp) / "recipe.pdf"
        pages = render(card, pdf)
        title = re.sub(r"[^\w .,'&()-]", "", checked(card)["title"])[:60] or "Recipe"
        proc = subprocess.run(["lp", "-d", QUEUE, "-t", f"Recipe: {title}", "-o", "media=Letter",
                               "-o", "sides=one-sided", str(pdf)], capture_output=True, text=True, timeout=DEADLINE)
    if proc.returncode != 0:
        print(f"recipe-print: lp: {proc.stderr.strip()[:300]}", file=sys.stderr)
        raise Bad("The printer didn't take it. Is it on?")
    m = re.search(r"request id is (\S+)", proc.stdout)
    return {"job": m.group(1) if m else None, "pages": pages}


def serve_one(conn):
    try:
        conn.settimeout(DEADLINE)
        data = b""
        while not data.endswith(b"\n") and len(data) <= MAX_CARD:
            chunk = conn.recv(65536)
            if not chunk:
                break
            data += chunk
        try:
            if len(data) > MAX_CARD:
                raise Bad("that card is too big")
            try:
                card = json.loads(data.decode("utf-8"))
            except ValueError:
                raise Bad("the card isn't JSON") from None
            reply = {"ok": True, **send(card)}
            print(f"recipe-print: printed job={reply['job']} pages={reply['pages']}", file=sys.stderr)
        except Bad as err:
            reply = {"ok": False, "error": str(err)}
        except Exception as err:  # noqa: BLE001 - the caller gets a reason, the journal the detail
            print(f"recipe-print: {type(err).__name__}: {err}", file=sys.stderr)
            reply = {"ok": False, "error": "The print service hit an error, so nothing was printed."}
        conn.sendall(json.dumps(reply).encode() + b"\n")
    except (OSError, socket.timeout):
        pass
    finally:
        conn.close()


def listener():
    if os.environ.get("LISTEN_FDS") == "1" and os.environ.get("LISTEN_PID") == str(os.getpid()):
        return socket.socket(fileno=3)
    path = os.environ["PRINT_LISTEN"]
    if os.path.exists(path):
        os.unlink(path)
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.bind(path)
    os.chmod(path, 0o660)
    sock.listen(4)
    return sock


def main():
    if sys.argv[1:2] == ["render"] and len(sys.argv) == 4:
        card = json.loads(pathlib.Path(sys.argv[2]).read_text())
        out = pathlib.Path(sys.argv[3])
        if out.suffix == ".html":
            out.write_text(page(card).replace('href="print.css"', f'href="{STYLE.as_uri()}"'))
            return
        print(f"{render(card, out)} page(s)")
        return
    os.umask(0o077)
    sock = listener()
    while True:
        conn, _ = sock.accept()
        serve_one(conn)


if __name__ == "__main__":
    main()

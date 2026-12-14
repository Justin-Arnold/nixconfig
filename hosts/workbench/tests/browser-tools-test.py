"""site-check and page-film on two small sites: one with a planted mistake
of every kind site-check fails on, and one without.

    browser-tools-test.py <site-check> <page-film>
"""
import json
import subprocess
import sys
import tempfile
import threading
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

SITE_CHECK, PAGE_FILM = sys.argv[1:3]
failed = []


def check(what, ok):
    print(("ok   " if ok else "FAIL ") + what)
    if not ok:
        failed.append(what)


HEAD = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>{title}</title>
<link rel="icon" href="data:,"><style>
body {{ margin: 0; font: 16px/1.5 sans-serif; background: #fff; color: #111; }}
main {{ padding: 24px; }}
{style}
</style></head><body><main>
"""

BAD = HEAD.format(title="Bad", style="""
.wide { width: 620px; height: 20px; background: #ccc; }
.faint { color: #e8e8e8; }
.reveal { opacity: 0; }
@keyframes spin { to { transform: rotate(1turn); } }
.spinner { width: 20px; height: 20px; background: #333; animation: spin 2s linear infinite; }
""") + """
<h1>Bad</h1>
<div class="wide"></div>
<p class="faint">This grey is far too light to read on white.</p>
<p><a href="/missing/">Gone</a> and <a href="#nope">nowhere</a></p>
<div><pre><code>nix run –extra-experimental-features flakes</code></pre>
<button type="button" class="copy" onclick="navigator.clipboard.writeText('nix run --extra-experimental-features flakes')">Copy</button></div>
<div><pre><code>echo hello</code></pre>
<button type="button" class="copy" onclick="navigator.clipboard.writeText('something else')">Copy</button></div>
<div class="command"><button type="button" disabled><code>nix profile add github:example/app</code></button></div>
<div class="spinner"></div>
<section class="reveal"><p>""" + "This paragraph waits for a script that never shows it. " * 8 + """</p></section>
<script>console.error("planted error");</script>
</main></body></html>
"""

GOOD = HEAD.format(title="Good", style="""
@keyframes rise { from { opacity: 0; transform: translateY(12px); } to { opacity: 1; transform: none; } }
h1 { animation: rise 600ms ease-out both; }
@keyframes spin { to { transform: rotate(1turn); } }
.spinner { width: 20px; height: 20px; background: #333; animation: spin 2s linear infinite; }
@media (prefers-reduced-motion: reduce) { h1, .spinner { animation: none; } }
pre { overflow-x: auto; }
""") + """
<h1>Good</h1>
<p>See <a href="/docs/#install">the docs</a>.</p>
<div><pre><code>nix run github:example/app</code></pre>
<button type="button" class="copy" onclick="navigator.clipboard.writeText(this.previousElementSibling.innerText)">Copy</button></div>
<figure><pre><code>npm ci
npm run dev</code></pre>
<button type="button" class="copy" data-code="npm ci&#127;npm run dev"
  onclick="navigator.clipboard.writeText(this.dataset.code.replace(/\\x7f/g, '\\n'))">Copy</button></figure>
<div class="spinner" aria-hidden="true"></div>
<div style="height: 2400px"></div>
</main></body></html>
"""

DOCS = HEAD.format(title="Docs", style="") + """<h1>Docs</h1><h2 id="install">Install</h2>
<p><a href="/">Home</a></p></main></body></html>
"""


def run(*cmd):
    return subprocess.run(cmd, capture_output=True, text=True, timeout=600)


with tempfile.TemporaryDirectory() as tmp:
    tmp = Path(tmp)
    (tmp / "bad").mkdir()
    (tmp / "bad/index.html").write_text(BAD)
    (tmp / "good/docs").mkdir(parents=True)
    (tmp / "good/index.html").write_text(GOOD)
    (tmp / "good/docs/index.html").write_text(DOCS)

    r = run(SITE_CHECK, str(tmp / "bad"), str(tmp / "bad-out"))
    print(r.stdout + r.stderr)
    fails = [line for line in r.stdout.splitlines() if line.startswith("FAIL")]
    check("site-check fails the planted site", r.returncode == 1)

    def found(what, *words):
        check(f"  ...on {what}", any(all(w in line for w in words) for line in fails))

    found("sideways scrolling at 390 px", "scrolls sideways at 390 px", "div.wide")
    found("low contrast", "axe color-contrast", "serious")
    found("a broken link", "broken link /missing/")
    found("a missing anchor", "broken link #nope", "no such anchor")
    found("an en dash in a command", "dash or curly quote inside code", "–extra")
    found("a copy button that copies other text", "copy button by 'echo hello' copied 'something else'")
    found("a console error", "console error", "planted error")
    found("text left invisible without JavaScript", "invisible without JavaScript")
    found("text left invisible with reduced motion", "invisible with reduced motion")
    found("a loop reduced motion doesn't stop", "loop forever", "with reduced motion on")
    found("a command left in a disabled button without JavaScript", "without JavaScript, 1 command(s) can't be selected",
          "nix profile add")
    check("  ...the dash once, not again as a copy mismatch", not any("copy button" in f and "–extra" in f for f in fails))
    report = json.loads((tmp / "bad-out/report.json").read_text())
    check("  ...and writes report.json with the same failures", report["fails"] == [f[5:] for f in fails])

    r = run(SITE_CHECK, str(tmp / "good"), str(tmp / "good-out"))
    print(r.stdout + r.stderr)
    check("site-check passes the clean site, both pages, a copy button that keeps its lines in data-code too", r.returncode == 0 and "2 page(s) checked: 0 failure(s)" in r.stdout)
    check("  ...noting the loop that runs with motion on", "loop forever (spin); fine only if they can be paused" in r.stdout)
    r = run(SITE_CHECK)
    check("site-check with nothing to check says how it's used", r.returncode != 0 and "site-check [--ignore" in r.stderr)

    # page-film needs a URL.
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), partial(SimpleHTTPRequestHandler, directory=str(tmp / "good")))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{httpd.server_address[1]}/"
    r = run(PAGE_FILM, url, str(tmp / "film"), "1024", "390")
    print(r.stdout + r.stderr)
    check("page-film films the page", r.returncode == 0)
    out = tmp / "film"
    check("  ...an mp4 a width", all((out / f"{w}.mp4").stat().st_size > 1000 for w in (1024, 390)))
    check("  ...and contact sheets of its frames", (out / "1024-sheet-01.png").is_file() and (out / "390-sheet-01.png").is_file())
    log = json.loads((out / "motion.json").read_text())["widths"]["1024"]
    rise = [a for a in log["animations"] if a["name"] == "rise"]
    check("  ...logging the entrance with its duration and easing",
          rise and rise[0]["duration"] == 600 and rise[0]["easing"] == "ease-out" and rise[0]["at"] < 2500)
    check("  ...and the loop", any(a["name"] == "spin" and a["iterations"] == "infinite" for a in log["animations"]))
    check("  ...in the summary too", "loops forever: spin on div.spinner" in r.stdout and "entrance: " in r.stdout)
    r = run(PAGE_FILM, "--reduced-motion", url, str(tmp / "film-reduced"), "1024")
    log = json.loads((tmp / "film-reduced/motion.json").read_text())["widths"]["1024"]
    check("with reduced motion, nothing of the page's moves", r.returncode == 0
          and not [a for a in log["animations"] if a["name"] in ("rise", "spin")])
    httpd.shutdown()

if failed:
    print(f"{len(failed)} failed")
    sys.exit(1)
print("all passed")

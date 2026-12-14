"""Checks a built site in a real browser, for what a reviewer would catch and
what nobody sees by looking.

    site-check [--ignore <axe rule>]... <url or folder> [out dir]

A folder is served on a local port. From the home page it follows the
site's own links, up to 80 pages, and checks every page.

It fails (exit 1) on:
  - sideways scrolling at 390 px
  - serious or critical axe findings (--ignore a rule the framework causes,
    and say so)
  - broken links and anchors
  - a copy button that copies other text than the command it shows
  - an en or em dash before a letter, or a curly quote, inside code: a
    command someone types from it breaks
  - console errors
  - commands that can't be selected or copied without JavaScript
  - on the home page: text still invisible after a scroll-through with
    reduced motion or without JavaScript, and animations that loop forever
    with reduced motion on

It notes, without failing: page weight, fonts, requests to other hosts,
focus that doesn't show, code blocks without a copy button, and
animations that loop forever with motion on (fine if they can be paused).

Writes <out>/report.json (./site-check unless given) and prints one line a
finding.
"""
import json
import os
import re
import sys
import threading
from collections import Counter
from functools import partial
from html.parser import HTMLParser
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urljoin, urldefrag, urlparse

from playwright.sync_api import sync_playwright

MAX_PAGES = 80
# A dash where a command has "--": the dash check fails it once, so the copy
# check doesn't fail it again.
DASH = re.compile("[\u2013\u2014](?=[A-Za-z-])")


class Quiet(SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


# Every way a page might copy: clipboard.writeText, setData in a copy event,
# or execCommand("copy") on a selection.
RECORD_COPIES = """
window.__copied = [];
const wt = navigator.clipboard && navigator.clipboard.writeText;
if (wt) navigator.clipboard.writeText = function (t) {
  window.__copied.push(String(t)); return wt.call(navigator.clipboard, t).catch(() => {});
};
const sd = DataTransfer.prototype.setData;
DataTransfer.prototype.setData = function (k, v) {
  if (/text/.test(k)) window.__copied.push(String(v)); return sd.call(this, k, v);
};
document.addEventListener('copy', () => {
  const s = String(getSelection()); if (s) window.__copied.push(s);
}, true);
"""

SCROLL = """async () => {
  const step = Math.max(200, innerHeight * 0.6);
  for (let y = 0; y < document.documentElement.scrollHeight; y += step) {
    scrollTo(0, y); await new Promise(r => setTimeout(r, 100));
  }
  scrollTo(0, document.documentElement.scrollHeight);
  await new Promise(r => setTimeout(r, 400)); scrollTo(0, 0);
  await new Promise(r => setTimeout(r, 300));
}"""

# Text that's on the page but can't be seen: opacity near 0, or visibility
# hidden. display:none is left out: tabs and menus hide that way on purpose.
HIDDEN_TEXT = """() => {
  let hidden = 0, shown = 0; const samples = [];
  const w = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  while (w.nextNode()) {
    const n = w.currentNode, t = n.textContent.trim();
    if (!t) continue;
    const el = n.parentElement;
    if (el.closest('script,style,noscript,template,[aria-hidden="true"]')) continue;
    let op = 1, disp = true;
    for (let e = el; e; e = e.parentElement) {
      const s = getComputedStyle(e);
      op *= parseFloat(s.opacity); if (s.display === 'none') { disp = false; break; }
    }
    if (!disp) continue;
    if (op < 0.05 || getComputedStyle(el).visibility === 'hidden') {
      hidden += t.length; if (samples.length < 4) samples.push(t.slice(0, 60));
    } else shown += t.length;
  }
  return {hidden, shown, samples};
}"""

OVERFLOW = """() => {
  const W = document.documentElement.clientWidth, out = [];
  if (document.documentElement.scrollWidth <= W + 1) return {scrollWidth: document.documentElement.scrollWidth, width: W, culprits: []};
  for (const e of document.querySelectorAll('body *')) {
    const r = e.getBoundingClientRect();
    if (r.width && r.right > W + 1) {
      let p = e.parentElement, inner = false;
      for (; p; p = p.parentElement) { const o = getComputedStyle(p).overflowX; if (o !== 'visible') { inner = p !== document.body && p !== document.documentElement; break; } }
      if (!inner) out.push((e.tagName.toLowerCase() + (e.className && typeof e.className === 'string' ? '.' + e.className.trim().split(/\\s+/).slice(0, 2).join('.') : '')) + ' right=' + Math.round(r.right));
    }
  }
  return {scrollWidth: document.documentElement.scrollWidth, width: W, culprits: out.slice(0, 6)};
}"""

# Copy buttons: a button that says "copy" somewhere, and the code nearest it.
COPY_TARGETS = """() => {
  // Expressive Code keeps a block's lines in data-code, split by DEL.
  const norm = s => s.replace(/\\u00a0/g, ' ').replace(/\\u007f/g, '\\n').trim();
  const btns = [...document.querySelectorAll('button, [role="button"]')].filter(b => {
    const label = [b.getAttribute('aria-label'), b.title, b.className && String(b.className), b.dataset && JSON.stringify(b.dataset), b.textContent].join(' ');
    return /\\bcopy/i.test(label) && !/enlarge|zoom|open/i.test(b.getAttribute('aria-label') || '');
  });
  return btns.map((b, i) => {
    b.setAttribute('data-check-copy', i);
    let code = '';
    for (let p = b, d = 0; p && d < 6 && !code; p = p.parentElement, d++) {
      const c = p.querySelector && p.querySelector('pre, code');
      if (c) code = norm(c.innerText || c.textContent);
      if (!code && p.dataset && (p.dataset.code || p.dataset.copy || p.dataset.command)) code = norm(p.dataset.code || p.dataset.copy || p.dataset.command);
    }
    const r = b.getBoundingClientRect();
    return {i, code, visible: r.width > 0 && r.height > 0};
  });
}"""

PRE_BLOCKS = """() => [...document.querySelectorAll('pre')].map(p => {
  let has = false;
  for (let e = p, d = 0; e && d < 6 && !has; e = e.parentElement, d++)
    has = !!(e.querySelector && [...e.querySelectorAll('button,[role="button"]')].some(b => /copy/i.test([b.getAttribute('aria-label'), b.title, String(b.className), b.textContent].join(' '))));
  return {text: p.innerText.trim().slice(0, 80), copy: has};
})"""

# Typography that breaks a typed command: a dash before a letter, as in
# "–extra-experimental-features", or a curly quote.
CODE_TYPOGRAPHY = """() => [...document.querySelectorAll('pre, code, kbd, [data-code], [data-command]')]
  .filter(e => e.tagName === 'PRE' || !e.closest('pre'))
  .map(e => (e.dataset && (e.dataset.code || e.dataset.command)) || e.innerText || e.textContent || '')
  .filter(t => /[\\u2013\\u2014](?=[A-Za-z-])|[\\u2018\\u2019\\u201c\\u201d]/.test(t))
  .map(t => t.trim().slice(0, 80))"""

# Commands that can't be selected or copied: in a disabled control, as when
# a script is meant to enable it, or with user-select: none.
DEAD_CODE = """() => [...document.querySelectorAll('pre, code')]
  .filter(e => (e.tagName === 'PRE' || !e.closest('pre')) && e.getClientRects().length)
  .filter(e => e.closest('button:disabled, [aria-disabled="true"]') || getComputedStyle(e).userSelect === 'none')
  .map(e => e.innerText.trim().slice(0, 80))"""

FONTS = """() => {
  const fam = sel => { const e = document.querySelector(sel); return e ? getComputedStyle(e).fontFamily : null; };
  const loaded = [...document.fonts].filter(f => f.status === 'loaded').map(f => f.family.replace(/["']/g, ''));
  return {headings: fam('h1'), body: fam('main p') || fam('p'), code: fam('pre code') || fam('code'), loaded: [...new Set(loaded)]};
}"""

ANIMS = """() => {
  const a = document.getAnimations().filter(x => x.playState === 'running');
  const inf = a.filter(x => x.effect && x.effect.getTiming().iterations === Infinity);
  const name = x => x.animationName || x.transitionProperty || x.constructor.name;
  return {running: a.length, infinite: inf.length, names: [...new Set(inf.map(name))].slice(0, 8)};
}"""

FOCUS = """async () => {
  const keys = ['outlineStyle','outlineWidth','outlineColor','boxShadow','backgroundColor','color','textDecorationLine','borderColor'];
  const els = [...document.querySelectorAll('a[href], button, input, select, textarea, [tabindex]:not([tabindex="-1"]), summary')]
    .filter(e => { const r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0; }).slice(0, 20);
  const bad = [];
  for (const e of els) {
    e.blur(); const a = getComputedStyle(e); const before = keys.map(k => a[k]).join('|');
    e.focus(); await new Promise(r => setTimeout(r, 30));
    const b = getComputedStyle(e); const after = keys.map(k => b[k]).join('|');
    const outline = b.outlineStyle !== 'none' && parseFloat(b.outlineWidth) > 0;
    if (before === after && !outline) bad.push((e.tagName + ' ' + (e.textContent || e.getAttribute('aria-label') || '').trim()).slice(0, 50));
    e.blur();
  }
  return {checked: els.length, noVisibleFocus: bad};
}"""


class Refs(HTMLParser):
    """The links, sources and ids in a page."""

    def __init__(self):
        super().__init__()
        self.links, self.refs, self.ids = [], [], set()

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if a.get("id"):
            self.ids.add(a["id"])
        if tag == "a" and a.get("name"):
            self.ids.add(a["name"])
        if tag == "a" and a.get("href"):
            self.links.append(a["href"])
        for k in ("href", "src"):
            if a.get(k) and not (tag == "link" and a.get("rel") in ("preconnect", "dns-prefetch")):
                self.refs.append(a[k])
        if a.get("srcset"):
            self.refs += [part.strip().split()[0] for part in a["srcset"].split(",") if part.strip()]


def is_page(path):
    last = path.rsplit("/", 1)[-1]
    return path.endswith("/") or last.endswith(".html") or "." not in last


class Site:
    """The site's pages, found by following its own links, and its links checked."""

    def __init__(self, request, start):
        self.request, self.start = request, start
        self.origin = "{0.scheme}://{0.netloc}".format(urlparse(start))
        self.status, self.html = {}, {}

    def fetch(self, url):
        if url not in self.status:
            try:
                r = self.request.get(url, timeout=20000, max_redirects=5)
                self.status[url] = r.status
                if r.ok and "html" in (r.headers.get("content-type") or ""):
                    self.html[url] = r.text()
            except Exception as e:  # noqa: BLE001 - a failed fetch is a finding
                self.status[url] = f"error: {str(e)[:80]}"
        return self.status[url]

    def crawl(self):
        pages, queue, refs = [], [self.start], {}
        while queue and len(pages) < MAX_PAGES:
            url = queue.pop(0)
            if url in refs:
                continue
            self.fetch(url)
            parsed = Refs()
            parsed.feed(self.html.get(url, ""))
            refs[url] = parsed
            if url in self.html:
                pages.append(url)
            for href in parsed.links:
                target, _ = urldefrag(urljoin(url, href))
                if target.startswith(self.origin) and is_page(urlparse(target).path) and target not in refs:
                    queue.append(target.split("?")[0])
        return pages, refs

    def links(self, refs):
        broken, external = [], Counter()
        for page, parsed in refs.items():
            for ref in parsed.refs:
                if ref.startswith(("mailto:", "tel:", "data:", "javascript:")):
                    continue
                full = urljoin(page, ref)
                target, frag = urldefrag(full)
                if not target.startswith(self.origin):
                    external[urlparse(target).netloc] += 1
                    continue
                status = self.fetch(target)
                if not isinstance(status, int) or status >= 400:
                    broken.append({"page": page, "ref": ref, "why": str(status)})
                elif frag and target in self.html:
                    t = refs.get(target)
                    if t is None:
                        t = Refs()
                        t.feed(self.html[target])
                    if unquote(frag) not in t.ids:
                        broken.append({"page": page, "ref": ref, "why": "no such anchor"})
        uniq = {(b["page"], b["ref"]): b for b in broken}
        return list(uniq.values()), dict(external)


def path_of(url):
    return urlparse(url).path or "/"


def check(browser, start, axe_src, ignore, out):
    fails, notes = [], []
    res = {"pages": {}}
    ctx = browser.new_context(viewport={"width": 1440, "height": 900})
    site = Site(ctx.request, start)
    pages, refs = site.crawl()
    if not pages:
        return {"pages": {}, "fails": [f"{start} isn't a page: {site.status.get(start)}"], "notes": []}
    broken, external = site.links(refs)
    res["links"] = {"broken": broken, "external": external}
    for b in broken:
        fails.append(f"{path_of(b['page'])}: broken link {b['ref']} ({b['why']})")
    if external:
        notes.append(f"links to other hosts: {', '.join(sorted(external))}")

    ctx.add_init_script(RECORD_COPIES)
    signatures = Counter()
    for url in pages:
        path = path_of(url)
        page = ctx.new_page()
        errors, urls = [], []
        page.on("console", lambda m: errors.append(m.text[:200]) if m.type == "error" else None)
        page.on("pageerror", lambda e: errors.append("pageerror: " + str(e)[:200]))
        page.on("response", lambda r: urls.append((r.url, r.status, r.headers.get("content-length"))))
        page.goto(url, wait_until="load")
        page.wait_for_timeout(500)
        page.evaluate(SCROLL)
        info = {"errors": errors}
        for e in errors:
            fails.append(f"{path}: console error: {e}")
        page.add_script_tag(content=axe_src)
        ax = page.evaluate("async () => (await axe.run(document, {resultTypes: ['violations']})).violations"
                           ".map(v => ({id: v.id, impact: v.impact, nodes: v.nodes.length, sample: v.nodes[0] && v.nodes[0].target.join(' ')}))")
        info["axe"] = ax
        for v in ax:
            if v["id"] in ignore:
                continue
            line = f"{path}: axe {v['id']} ({v['impact']}) on {v['nodes']} element(s), e.g. {v['sample']}"
            (fails if v["impact"] in ("serious", "critical") else notes).append(line)
        for t in page.evaluate(CODE_TYPOGRAPHY):
            fails.append(f"{path}: a dash or curly quote inside code breaks a typed command: {t!r}")
        pres = page.evaluate(PRE_BLOCKS)
        info["code_blocks"] = len(pres)
        without = [p["text"] for p in pres if not p["copy"]]
        if without:
            notes.append(f"{path}: {len(without)} code block(s) without a copy button, e.g. {without[0]!r}")
        copies = []
        for t in page.evaluate(COPY_TARGETS):
            if not t["visible"]:
                continue
            page.evaluate("window.__copied = []")
            try:
                page.click(f'[data-check-copy="{t["i"]}"]', timeout=2000)
            except Exception as e:  # noqa: BLE001 - a button that can't be clicked is a finding
                copies.append({"code": t["code"][:80], "ok": False, "why": "click failed: " + str(e)[:80]})
                continue
            page.wait_for_timeout(250)
            got = page.evaluate("window.__copied")
            norm = lambda s: re.sub(r"\s+", " ", re.sub(r"^\$\s*", "", DASH.sub("--", s.strip()), flags=re.M)).strip()  # noqa: E731
            ok = bool(got) and (not t["code"] or norm(got[-1]) == norm(t["code"]))
            copies.append({"code": t["code"][:80], "copied": got[-1][:80] if got else None, "ok": ok})
        info["copy"] = copies
        for c in copies:
            if not c["ok"]:
                fails.append(f"{path}: copy button by {c['code']!r} copied {c.get('copied') or c.get('why') or 'nothing'!r}")
        if url == pages[0]:
            info["fonts"] = page.evaluate(FONTS)
            notes.append(f"fonts loaded: {', '.join(info['fonts']['loaded']) or 'none'}")
            page.keyboard.press("Tab")
            focus = page.evaluate(FOCUS)
            info["focus"] = focus
            if focus["noVisibleFocus"]:
                notes.append(f"{path}: focus doesn't show on {', '.join(focus['noVisibleFocus'][:4])}")
            here = urlparse(start).netloc
            others = sorted({urlparse(u).netloc for u, _, _ in urls if urlparse(u).netloc != here})
            if others:
                notes.append(f"{path}: requests to other hosts: {', '.join(others)}")
            size = sum(int(n) for _, s, n in urls if n and n.isdigit())
            res["home"] = {"requests": len(urls), "bytes_with_length": size, "other_hosts": others}
            notes.append(f"home page: {len(urls)} requests, about {size // 1024} KB")
        res["pages"][path] = info
        page.close()
    ctx.close()

    # Phone width: sideways scrolling on every page.
    ctx = browser.new_context(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True)
    res["overflow_390"] = {}
    for url in pages:
        page = ctx.new_page()
        page.goto(url, wait_until="load")
        page.wait_for_timeout(400)
        page.evaluate(SCROLL)
        o = page.evaluate(OVERFLOW)
        if o["scrollWidth"] > o["width"] + 1:
            res["overflow_390"][path_of(url)] = o
            fails.append(f"{path_of(url)}: scrolls sideways at 390 px ({o['scrollWidth']} px wide): "
                         + ", ".join(o["culprits"][:3]))
        page.close()
    ctx.close()

    # Without JavaScript: commands that can't be selected or copied.
    ctx = browser.new_context(viewport={"width": 1440, "height": 900}, java_script_enabled=False)
    res["dead_code"] = {}
    for url in pages:
        page = ctx.new_page()
        page.goto(url, wait_until="load")
        dead = page.evaluate(DEAD_CODE)
        if dead:
            res["dead_code"][path_of(url)] = dead
            fails.append(f"{path_of(url)}: without JavaScript, {len(dead)} command(s) can't be selected or copied, "
                         f"e.g. {dead[0]!r}")
        page.close()
    ctx.close()

    # The home page with motion, with reduced motion, and without JavaScript.
    for name, opts in (("motion", {"reduced_motion": "no-preference"}),
                       ("reduce", {"reduced_motion": "reduce"}),
                       ("nojs", {"java_script_enabled": False})):
        ctx = browser.new_context(viewport={"width": 1440, "height": 900}, **opts)
        page = ctx.new_page()
        page.goto(start, wait_until="load")
        page.wait_for_timeout(800)
        if name != "nojs":
            page.evaluate(SCROLL)
        else:
            for _ in range(40):
                page.mouse.wheel(0, 600)
                page.wait_for_timeout(50)
            page.mouse.wheel(0, -40000)
        page.wait_for_timeout(1200)
        text = page.evaluate(HIDDEN_TEXT)
        r = {"text": text}
        if name != "nojs":
            r["animations"] = page.evaluate(ANIMS)
        if name in ("reduce", "nojs"):
            page.screenshot(path=str(out / f"home-{name}.png"), full_page=True)
            if text["hidden"] > max(200, text["shown"] * 0.05):
                why = "with reduced motion" if name == "reduce" else "without JavaScript"
                fails.append(f"home page: {text['hidden']} characters of text stay invisible {why}, e.g. {text['samples'][:2]}")
        anims = r.get("animations")
        if anims and anims["infinite"]:
            line = f"home page: {anims['infinite']} animation(s) loop forever ({', '.join(anims['names'])})"
            if name == "reduce":
                fails.append(line + " with reduced motion on")
            else:
                notes.append(line + "; fine only if they can be paused")
        res[name] = r
        ctx.close()
    res["fails"], res["notes"] = fails, notes
    return res


def main(args):
    ignore = set()
    while args and args[0] == "--ignore" and len(args) > 1:
        ignore.add(args[1])
        args = args[2:]
    if not args or len(args) > 2 or any(a.startswith("-") for a in args):
        sys.exit(__doc__.strip())
    target = args[0]
    out = Path(args[1] if len(args) > 1 else "site-check")
    out.mkdir(parents=True, exist_ok=True)
    axe_src = Path(os.environ["SITE_CHECK_AXE"]).read_text()
    httpd = None
    if not re.match(r"https?://", target):
        root = Path(target)
        if not (root / "index.html").is_file():
            sys.exit(f"site-check: {root} has no index.html; give the built folder (dist) or a URL")
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), partial(Quiet, directory=str(root)))
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        target = f"http://127.0.0.1:{httpd.server_address[1]}/"
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        res = check(browser, target, axe_src, ignore, out)
        browser.close()
    if httpd:
        httpd.shutdown()
    (out / "report.json").write_text(json.dumps(res, indent=1))
    pages = len(res["pages"])
    for line in res["fails"]:
        print("FAIL", line)
    for line in res["notes"]:
        print("note", line)
    print(f"{pages} page(s) checked: {len(res['fails'])} failure(s), {len(res['notes'])} note(s). "
          f"Details in {out / 'report.json'}.")
    sys.exit(1 if res["fails"] else 0)


if __name__ == "__main__":
    main(sys.argv[1:])

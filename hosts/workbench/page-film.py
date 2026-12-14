"""Films a page's motion, for whoever judges it: a short video for a person,
contact sheets for a model, and a log of every animation.

    page-film [--reduced-motion] <url> <dir> [width ...]

At 1440 and 390 px unless widths are given, it loads the page, waits on the
entrance, scrolls to the bottom at a steady pace and back, then (on a
desktop width) hovers the first few links and buttons and tabs through a
few. For each width it writes:

  <dir>/<width>.mp4              the film, H.264, under 25 seconds
  <dir>/<width>-sheet-NN.png     its frames, 4 a second, 20 to a sheet
  <dir>/motion.json              what moved, how long, how it eased, how
                                 often; layout shift; slow frames

and prints a short summary. Scroll-linked and hover motion are fine; what
to look at is an entrance that's missing or clumsy, motion that loops
forever, layout properties animating, and layout shift.
"""
import json
import pathlib
import shutil
import subprocess
import sys
import tempfile
import time
from collections import Counter

from playwright.sync_api import sync_playwright

WIDTHS = [1440, 390]
FPS = 4
PER_SHEET = 20

# Watches the page from the start: each animation once, with its timing and
# what it animates, layout shift, slow frames, and elements whose inline
# style a script keeps changing (motion libraries that don't use the
# Web Animations API).
WATCH = """
(() => {
  const t0 = performance.now();
  const seen = new WeakSet(), anims = [], shifts = [], slow = [], styled = new Map();
  const LAYOUT = /^(width|height|top|left|right|bottom|margin|padding|inset|font-size|line-height|border-width|gap|grid)/;
  const name = el => {
    if (!el || !el.tagName) return '?';
    let s = el.tagName.toLowerCase();
    if (el.id) s += '#' + el.id;
    else if (typeof el.className === 'string' && el.className.trim()) s += '.' + el.className.trim().split(/\\s+/).slice(0, 2).join('.');
    return s;
  };
  const poll = () => {
    for (const a of document.getAnimations()) {
      if (seen.has(a)) continue;
      seen.add(a);
      const e = a.effect, t = e ? e.getTiming() : {};
      let props = [], easing = t.easing;
      try {
        const kf = e.getKeyframes();
        props = [...new Set(kf.flatMap(k => Object.keys(k)).filter(k => !['offset', 'easing', 'composite', 'computedOffset'].includes(k)))];
        // A CSS animation eases each keyframe, not the whole.
        if (easing === 'linear' && kf.length && kf[0].easing && kf[0].easing !== 'linear') easing = kf[0].easing;
      } catch (_) {}
      const scroll = a.timeline && a.timeline.constructor && a.timeline.constructor.name !== 'DocumentTimeline';
      anims.push({
        at: Math.round(performance.now() - t0),
        kind: a.constructor.name === 'CSSAnimation' ? 'css animation' : a.constructor.name === 'CSSTransition' ? 'css transition' : 'script (WAAPI)',
        name: a.animationName || a.transitionProperty || a.id || '',
        target: name(e && e.target),
        duration: typeof t.duration === 'number' ? Math.round(t.duration) : String(t.duration),
        delay: Math.round(t.delay || 0),
        easing,
        iterations: t.iterations === Infinity ? 'infinite' : t.iterations,
        scrollLinked: !!scroll,
        props,
        layoutProps: props.filter(p => LAYOUT.test(p.replace(/[A-Z]/g, m => '-' + m.toLowerCase()))),
      });
    }
  };
  setInterval(poll, 100);
  document.addEventListener('DOMContentLoaded', poll);
  try {
    new PerformanceObserver(l => { for (const e of l.getEntries()) if (!e.hadRecentInput) shifts.push({at: Math.round(e.startTime), value: +e.value.toFixed(4)}); })
      .observe({type: 'layout-shift', buffered: true});
  } catch (_) {}
  try {
    new PerformanceObserver(l => { for (const e of l.getEntries()) slow.push({at: Math.round(e.startTime), ms: Math.round(e.duration)}); })
      .observe({type: 'long-animation-frame', buffered: true});
  } catch (_) {}
  const mo = new MutationObserver(ms => {
    for (const m of ms) if (m.attributeName === 'style') styled.set(m.target, (styled.get(m.target) || 0) + 1);
  });
  const start = () => mo.observe(document.documentElement, {subtree: true, attributes: true, attributeFilter: ['style']});
  if (document.documentElement) start(); else document.addEventListener('DOMContentLoaded', start);
  window.__motion = () => {
    poll();
    const top = [...styled.entries()].sort((a, b) => b[1] - a[1]).slice(0, 8).map(([el, n]) => ({target: name(el), changes: n}));
    return {animations: anims, layoutShift: +shifts.reduce((s, e) => s + e.value, 0).toFixed(4), shifts: shifts.slice(0, 20),
            slowFrames: slow.length, slowestFrameMs: slow.reduce((m, e) => Math.max(m, e.ms), 0), scriptStyled: top};
  };
})();
"""

HOVERABLE = """() => [...document.querySelectorAll('a[href], button, [role="button"], [role="tab"]')]
  .filter(e => { const r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0 && r.top >= 0 && r.bottom <= innerHeight; })
  .slice(0, 6).map(e => { const r = e.getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; })"""


def ffmpeg(*args):
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *args], check=True)


def tour(page, width):
    """The same walk through every page, so films compare."""
    page.wait_for_load_state("load")
    page.wait_for_timeout(1800)
    height = page.evaluate("document.documentElement.scrollHeight - innerHeight")
    page.mouse.move(width / 2, 200)
    # A steady scroll that takes 4 to 12 seconds, however long the page is.
    seconds = min(12, max(4, height / 900))
    steps = max(1, int(seconds * 10))
    for _ in range(steps):
        page.mouse.wheel(0, height / steps)
        page.wait_for_timeout(100)
    page.wait_for_timeout(1000)
    page.evaluate("scrollTo({top: 0, behavior: 'instant'})")
    page.wait_for_timeout(1200)
    if width >= 768:
        for x, y in page.evaluate(HOVERABLE):
            page.mouse.move(x, y, steps=5)
            page.wait_for_timeout(450)
        page.mouse.move(width / 2, 10)
        for _ in range(5):
            page.keyboard.press("Tab")
            page.wait_for_timeout(300)
    page.wait_for_timeout(500)


def film(browser, url, width, reduced, out, scratch):
    video_dir = scratch / str(width)
    size = {"width": width, "height": 844 if width < 768 else 900}
    phone = width < 768
    ctx = browser.new_context(viewport=size, record_video_dir=str(video_dir), record_video_size=size,
                              reduced_motion="reduce" if reduced else "no-preference",
                              is_mobile=phone, has_touch=phone)
    ctx.add_init_script(WATCH)
    page = ctx.new_page()
    # The film starts with the page; cut the blank part before it loads.
    opened = time.monotonic()
    page.goto(url, wait_until="commit")
    started = time.monotonic() - opened
    tour(page, width)
    motion = page.evaluate("window.__motion()")
    video = page.video.path()
    ctx.close()

    mp4 = out / f"{width}.mp4"
    # From just before the page draws, at most 25 seconds, even
    # dimensions for H.264, and the index at the front so phones play it at once.
    ffmpeg("-ss", f"{max(0, started - 0.1):.2f}", "-i", video, "-t", "25",
           "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2", "-c:v", "libx264", "-preset", "veryfast",
           "-crf", "26", "-pix_fmt", "yuv420p", "-movflags", "+faststart", "-an", str(mp4))
    for old in out.glob(f"{width}-sheet-*.png"):
        old.unlink()
    cols = 5 if not phone else 10
    thumb = "scale=360:-2" if not phone else "scale=180:-2"
    ffmpeg("-i", str(mp4), "-vf", f"fps={FPS},{thumb},tile={cols}x{PER_SHEET // cols}:padding=4:color=gray",
           str(out / f"{width}-sheet-%02d.png"))
    sheets = sorted(out.glob(f"{width}-sheet-*.png"))
    return {"film": mp4.name, "sheets": [s.name for s in sheets],
            "sheet_seconds": PER_SHEET / FPS, **motion}


def kinds(anims, key, most=6):
    """The animations grouped by key, the commonest first, counted."""
    counts = Counter(key(a) for a in anims)
    out = [f"{k} ×{n}" if n > 1 else k for k, n in counts.most_common(most)]
    if len(counts) > most:
        out.append(f"{len(counts) - most} more")
    return ", ".join(out)


def summary(width, m):
    anims = [a for a in m["animations"] if not (a["kind"] == "css transition" and a["duration"] in (0, "0"))]
    lines = [f"{width} px: {m['film']}, {len(m['sheets'])} sheet(s) of {m['sheet_seconds']:g} s each "
             f"(read left to right, top to bottom, {FPS} frames a second)"]
    early = [a for a in anims if a["at"] < 2500 and not a["scrollLinked"]]
    lines.append(f"  entrance: {len(early)} animation(s) in the first 2.5 s"
                 + (": " + kinds(early, lambda a: f"{a['name'] or a['kind']} {a['duration']}ms {a['easing']}") if early else ""))
    loops = [a for a in anims if a["iterations"] == "infinite"]
    if loops:
        lines.append("  loops forever: " + kinds(loops, lambda a: f"{a['name'] or a['kind']} on {a['target']}"))
    layout = [a for a in anims if a["layoutProps"]]
    if layout:
        lines.append("  animates layout: " + kinds(layout, lambda a: f"{'/'.join(a['layoutProps'])} on {a['target']}"))
    scroll = [a for a in anims if a["scrollLinked"]]
    if scroll:
        lines.append(f"  scroll-linked: {len(scroll)}")
    if m["scriptStyled"]:
        lines.append("  moved by script: " + ", ".join(f"{s['target']} ({s['changes']} changes)" for s in m["scriptStyled"][:4]))
    lines.append(f"  {len(anims)} animation(s) in all; layout shift {m['layoutShift']}; "
                 f"{m['slowFrames']} slow frame(s), slowest {m['slowestFrameMs']} ms")
    return lines


def main(args):
    reduced = "--reduced-motion" in args
    args = [a for a in args if a != "--reduced-motion"]
    if len(args) < 2 or any(a.startswith("-") for a in args):
        sys.exit(__doc__.strip())
    url, out = args[0], pathlib.Path(args[1])
    widths = [int(w) for w in args[2:]] or WIDTHS
    out.mkdir(parents=True, exist_ok=True)
    scratch = pathlib.Path(tempfile.mkdtemp(prefix="page-film-"))
    log = {"url": url, "reducedMotion": reduced, "widths": {}}
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            for width in widths:
                log["widths"][str(width)] = film(browser, url, width, reduced, out, scratch)
            browser.close()
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    (out / "motion.json").write_text(json.dumps(log, indent=1))
    for width, m in log["widths"].items():
        print("\n".join(summary(width, m)))
    print(f"Details in {out / 'motion.json'}.")


if __name__ == "__main__":
    main(sys.argv[1:])

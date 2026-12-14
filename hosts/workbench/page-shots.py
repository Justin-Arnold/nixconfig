"""Full-page screenshots of a page at a phone's, a tablet's and a desktop's width.

    page-shots [--reduced-motion] <url> <dir> [width ...]

Writes <dir>/<width>.png, at 390, 768 and 1440 px unless widths are given,
and prints each path. It waits for the network to go quiet and a moment more,
so animations that settle are caught settled. --reduced-motion asks the page
for reduced motion, to see what someone with that setting gets.
"""
import pathlib
import sys

from playwright.sync_api import sync_playwright

WIDTHS = [390, 768, 1440]


def main(args):
    reduced = "--reduced-motion" in args
    args = [a for a in args if a != "--reduced-motion"]
    if len(args) < 2 or any(a.startswith("-") for a in args):
        sys.exit(__doc__.strip())
    url, out = args[0], pathlib.Path(args[1])
    widths = [int(w) for w in args[2:]] or WIDTHS
    out.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for width in widths:
            # A phone's screen is taller than it's wide; a desktop's isn't.
            page = browser.new_page(viewport={"width": width, "height": 844 if width < 768 else 900},
                                    reduced_motion="reduce" if reduced else "no-preference")
            page.goto(url, wait_until="networkidle")
            page.wait_for_timeout(800)
            path = out / f"{width}.png"
            page.screenshot(path=str(path), full_page=True)
            page.close()
            print(path)
        browser.close()


if __name__ == "__main__":
    main(sys.argv[1:])

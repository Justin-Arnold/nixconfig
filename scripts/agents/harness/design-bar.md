This is the bar for anything people look at that you build or judge: sites, pages, app screens and dialogs. The issue's own rules win over it. A repo's `DESIGN.md` wins over any skill's palette or fonts.

## What Justin looks at first

He judges a page by its first minute. When nine builds of one site were ranked, his order followed motion most closely, then the details, then the look. Docs and install mattered to him, but they didn't decide the order.

- **A look with a point of view, taken from the product itself:** its panes, its keys, its way of working. A template dressed in the product's colours isn't one.
- **A hero with real impact.** It never blends into the page. The main image gets room, contrast and depth.
- **Layouts that break out of plain columns.** One centred column at 1440 px reads as a template.
- **Motion that feels planned, not added.** See "Motion" below.
- **The same thing done the same way everywhere.** If one code block has a title, an icon or a copy button, every one does, and copying shows it happened.
- **On a phone, lean, not a desktop page squeezed down.** A phone visit is "that's cool, I'll look later". Show fewer things and keep the hero's impact. Nothing should make the reader scroll past a long list.
- **Nothing broken on a phone:**
  - no sideways scrolling;
  - no word or command split mid-name;
  - images you can read or open;
  - tap targets big enough.
- **Words that are specific and true to the product.** Examples show the range of what it's for, not one kind of user.
- **Every piece earns its place.** No captions or "view full size" links unless they add something.
- **Content that does its job:**
  - an install guide installs;
  - a roadmap shows what comes in which release;
  - docs have the detail the landing page leaves out.
- **The basics:**
  - headings in order;
  - alt text;
  - AA contrast;
  - visible focus;
  - readable without JavaScript.

What loses isn't a stock font or a gradient on its own. It's poor execution: a hero that blends in, motion that feels unplanned, one part built two ways.

## Motion

- **Plan one entrance per view before you build it:** what comes in, in what order and how fast.
- **Set durations and easing.** Linear only for things that are mechanical.
- **Animate `transform` and `opacity`,** not layout (width, height, top, margin).
- **Nothing loops forever without a way to pause it.** With reduced motion nothing moves, and the page still reads and works.
- **Things respond:** hover, focus, press and copy each show something.

## Colour

- **Dark first,** on neutral greys. No blue backgrounds.
- **Red only for errors and destructive actions.**
- **Orange sparingly,** and the accent sparingly on large areas of text: keep it for small controls and markers.
- **Use the palette's exact tokens.** Don't make brighter cousins of them.

## Justin's calls

His verdicts on UI work, dated, with the newest first. Add to this list; don't rewrite it.

- **2026-12-14 (Phyle's site):**
  - **Docs:** the best had code blocks with titles, syntax highlighting, the language shown and a copy animation. They also had clear sections and full detail.
  - **Hero:** one drawn for the product, a pixel-art scene, beat every stock hero, and its colours carried through the whole page.
  - **Install:** short, with the real install first and "try it" played down, and the rest left to the docs. For a Nix app, the declarative install (a flake) leads.
  - **Roadmap:** one styled like the app, with marks for done, in progress and planned, beat a list of cards.
  - **Screenshots:** big and sharp, served for 2x screens, never soft JPEGs.
  - **Contrast:** a hero image the same colour as the page, with nothing setting it apart, made the whole page feel generic.

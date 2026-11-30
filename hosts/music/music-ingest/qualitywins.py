"""qualitywins: music-ingest's duplicate rules for beets.

beets' own `duplicate_action: upgrade` decides track by track: a new copy is
kept only when it beats the one in the library, and it joins the existing
album. beets compares bitrate alone; this plugin makes it lossless first,
then bitrate, and adds the rest of music-ingest's rules:

- Loose keys for `duplicate_keys`: qw_itemkey (artist and title) and
  qw_albumkey (album artist and album). They're casefolded, with accents
  and punctuation dropped, "feat. ..." taken out, and remaster, deluxe and
  explicit tags in brackets stripped. The library's old hand-entered tags
  have no MusicBrainz IDs and spell things a little differently, so exact
  keys would miss them. Brackets that change the recording, like
  "(acoustic)" or "(... remix)", stay in.
- A single song already on an album is skipped. beets only compares
  singletons with singletons, and a track is never taken out of an album.
- When an album lands, a single of the same song is taken out, if the
  album's copy at least matches its bitrate.
- Nothing is lost. Just before beets deletes a superseded file, a copy goes
  to the `replaced` folder, and every decision is appended to `decisions`
  as a JSON line, which music-ingest reads into its report.

Config (in beets' config.yaml):
    qualitywins:
        replaced: /mnt/media/music-review/replaced
        decisions: /var/lib/music-ingest/decisions.jsonl
"""

import datetime
import json
import os
import re
import shutil
import unicodedata

FEAT_BRACKET = re.compile(r"\s*[\(\[]\s*(?:feat|ft|featuring)\b\.?[^\)\]]*[\)\]]", re.I)
FEAT_TAIL = re.compile(r"\s+(?:feat|ft|featuring)\b\.?\s.*$", re.I)
NOISE_BRACKET = re.compile(
    r"""\s*[\(\[]\s*(?:
        (?:\d{4}\s+)?(?:digital(?:ly)?\s+)?remaster(?:ed)?(?:\s+\d{4})?(?:\s+(?:version|edition))?
      | (?:\d+(?:st|nd|rd|th)\s+anniversary\s+)?(?:deluxe|expanded|special)(?:\s+(?:edition|version))?
      | explicit(?:\s+version)?
      | clean(?:\s+version)?
      | bonus\s+track
      | (?:album|lp|original)\s+version
      | mono | stereo
    )\s*[\)\]]""",
    re.I | re.X,
)
NOISE_DASH = re.compile(r"\s+-\s+(?:\d{4}\s+)?remaster(?:ed)?(?:\s+\d{4})?(?:\s+version)?\s*$", re.I)


def normalize(text):
    """The loose form of an artist, title or album name used for matching."""
    text = str(text or "")
    for pattern in (FEAT_BRACKET, NOISE_BRACKET, NOISE_DASH, FEAT_TAIL):
        text = pattern.sub("", text)
    text = unicodedata.normalize("NFKD", text)
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = text.casefold().replace("&", " and ")
    text = re.sub(r"[\W_]+", " ", text)
    words = text.split()
    if len(words) > 1 and words[0] == "the":
        words = words[1:]
    return " ".join(words)


def key(*parts):
    """Normalized parts joined into one key, or "" if any part is empty."""
    parts = [normalize(p) for p in parts]
    return "\x1f".join(parts) if all(parts) else ""


def item_key(item):
    return key(item.get("artist"), item.get("title"))


def album_key(album):
    return key(album.get("albumartist") or album.get("artist"), album.get("album"))


def unique_unless_known(keyfn):
    """keyfn as a beets field: an object with no key gets one nothing else has,
    so beets' duplicate query never matches empty keys to each other."""
    return lambda obj: keyfn(obj) or f"\x00{id(obj)}"


LOSSLESS = {"FLAC", "ALAC", "WAV", "AIFF", "APE", "WAVPACK", "TTA", "DSF"}


def quality(item):
    """What "better" means here: lossless beats lossy, then the higher bitrate."""
    return (str(item.get("format") or "").upper() in LOSSLESS, item.get("bitrate") or 0)


def at_least_as_good(new, old):
    return quality(new) >= quality(old)


def resolve_upgrade(new_items, old_items, keys, dup_key):
    """beets' per-track upgrade decision, by quality() instead of bitrate alone.

    Returns (kept new items, superseded old items) like beets' own
    resolve_upgrade: a new item with no old match is kept; one with a match
    is kept only if it beats every old item with its key, which it then
    supersedes.
    """
    by_key = {}
    for old in old_items:
        by_key.setdefault(dup_key(old, keys), []).append(old)
    kept, superseded = [], []
    for new in new_items:
        group = by_key.get(dup_key(new, keys))
        if group is None:
            kept.append(new)
        elif quality(new) > max(quality(o) for o in group):
            kept.append(new)
            superseded.extend(group)
    return kept, superseded


def library_relative(path, directory):
    """path inside directory as a relative str, or None if it's outside."""
    path = os.fsdecode(path)
    directory = os.fsdecode(directory)
    rel = os.path.relpath(path, directory)
    return None if rel == ".." or rel.startswith(".." + os.sep) else rel


def free_path(path):
    """path, or path with " (2)", " (3)", ... before the extension if taken."""
    if not os.path.exists(path):
        return path
    stem, ext = os.path.splitext(path)
    n = 2
    while os.path.exists(f"{stem} ({n}){ext}"):
        n += 1
    return f"{stem} ({n}){ext}"


try:
    from beets import library, util
    from beets.importer import Action
    from beets.importer import tasks as beets_tasks
    from beets.plugins import BeetsPlugin
except ImportError:  # the tests load the rules above without beets
    BeetsPlugin = object
    beets_tasks = None

# beets' upgrade compares bitrates only (beets.importer.tasks.resolve_upgrade,
# beets 2.14). Swap in quality(), so lossless always beats lossy.
# pipeline-test.sh fails if a beets update moves this.
if beets_tasks is not None:
    if not hasattr(beets_tasks, "resolve_upgrade") or not hasattr(beets_tasks, "_item_dup_key"):
        raise ImportError("qualitywins: this beets has no tasks.resolve_upgrade to replace; check the upgrade rules")
    beets_tasks.resolve_upgrade = lambda new, old, keys: resolve_upgrade(new, old, keys, beets_tasks._item_dup_key)


class QualityWins(BeetsPlugin):
    def __init__(self):
        super().__init__()
        self.config.add({"replaced": None, "decisions": None})
        self.template_fields["qw_itemkey"] = unique_unless_known(item_key)
        self.album_template_fields["qw_albumkey"] = unique_unless_known(album_key)
        self.importing = False
        self.saved = set()
        self.register_listener("import_begin", self.on_begin)
        self.register_listener("import", self.on_end)
        self.register_listener("import_task_created", self.on_created)
        self.register_listener("import_task_choice", self.on_choice)
        self.register_listener("import_task_files", self.on_files)
        self.register_listener("item_removed", self.on_removed)

    # -- bookkeeping ---------------------------------------------------------

    def on_begin(self, session):
        self.importing = True
        self.lib = session.lib

    def on_end(self, lib, paths):
        self.importing = False

    def decide(self, action, path, reason, **extra):
        target = self.config["decisions"].get()
        record = {
            "time": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
            "action": action,
            "path": os.fsdecode(path),
            "reason": reason,
            **{k: os.fsdecode(v) if isinstance(v, bytes) else v for k, v in extra.items()},
        }
        self._log.info("{}: {} ({})", action, record["path"], reason)
        if target:
            with open(target, "a", encoding="utf-8") as out:
                out.write(json.dumps(record, ensure_ascii=False) + "\n")

    def save(self, item):
        """Copy item's file into the replaced folder before it goes."""
        path = os.fsdecode(item.path)
        if path in self.saved or not os.path.exists(path):
            return
        replaced = self.config["replaced"].get()
        if not replaced:
            # Better to stop the import than to let a file be deleted with
            # no copy kept.
            raise RuntimeError("qualitywins: `replaced` isn't set, so a superseded file would be lost")
        rel = library_relative(path, self.lib.directory) or os.path.basename(path)
        stamp = datetime.date.today().isoformat()
        dest = free_path(os.path.join(replaced, stamp, rel))
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        # Contents and times only: the NAS refuses chmod on its ACL
        # dataset, so copy2 (which copies the mode) would fail there.
        shutil.copyfile(path, dest)
        try:
            st = os.stat(path)
            os.utime(dest, ns=(st.st_atime_ns, st.st_mtime_ns))
        except OSError:
            pass
        self.saved.add(path)
        self.decide("replaced", path, "a better copy came in", moved_to=dest)

    # -- the rules -----------------------------------------------------------

    def on_album(self, lib, wanted):
        """A track in an album of the library with this item key, or None."""
        if not wanted:
            return None
        return next((old for old in lib.items() if old.album_id is not None and item_key(old) == wanted), None)

    def on_created(self, session, task):
        """A single song whose own tags name an album track is dropped before
        any lookup. This also covers imports without autotagging, which
        never send import_task_choice."""
        item = getattr(task, "item", None)
        if getattr(task, "is_album", True) or item is None:
            return None
        old = self.on_album(session.lib, item_key(item))
        if old is None:
            return None
        self.decide("skipped", item.path, "the library already has it on an album", existing=old.path)
        return []

    def on_choice(self, session, task):
        """The same, once MusicBrainz has named the song."""
        if task.is_album or task.skip or task.choice_flag not in (Action.APPLY, Action.ASIS):
            return
        old = self.on_album(session.lib, item_key(library.Item(session.lib, **task.chosen_info())))
        if old is not None:
            task.set_choice(Action.SKIP)
            self.decide("skipped", task.item.path, "the library already has it on an album", existing=old.path)

    def on_files(self, session, task):
        """An album that lands takes the place of singles of the same songs."""
        if not task.is_album:
            return
        new_items = {item_key(i): i for i in task.imported_items()}
        new_items.pop("", None)
        if not new_items:
            return
        for old in list(session.lib.items()):
            if old.album_id is not None:
                continue
            new = new_items.get(item_key(old))
            if new is None or os.fsdecode(new.path) == os.fsdecode(old.path):
                continue
            if at_least_as_good(new, old):
                self.save(old)
                # Not old.remove(): its item_removed event would come back
                # into this plugin from inside this handler, which beets
                # doesn't allow. The single is never in an album, so there's
                # no album row to tidy up.
                path = os.fsdecode(old.path)
                old._remove()
                os.remove(path)
                util.prune_dirs(os.path.dirname(path), session.lib.directory)
            else:
                self.decide("kept-both", old.path, "the single beats the album's copy", album_copy=new.path)

    def on_removed(self, item):
        """beets is about to delete a superseded file: keep a copy."""
        if self.importing and library_relative(item.path, self.lib.directory) is not None:
            self.save(item)

"""Tests for music_ingest.py and the qualitywins beets plugin.

    python3 -I test.py music_ingest.py qualitywins.py

The plugin's rules are tested without beets' import pipeline; the plugin
itself is only loaded, to check it registers with this beets.
"""

import importlib.util
import os
import pathlib
import sys
import tempfile
import unittest


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


ingest = load("music_ingest", sys.argv[1])
qw = load("qualitywins", sys.argv[2])


class Normalize(unittest.TestCase):
    def test_spellings_meet(self):
        same = [
            ("Sugar, We're Goin Down", "Sugar, We’re Goin’ Down"),
            ("Through the Fire and Flames", "Through The Fire And Flames (Remastered 2011)"),
            ("Holy Wars... The Punishment Due", "Holy Wars… The Punishment Due - 2004 Remaster"),
            ("Crazy", "Crazy (feat. Someone)"),
            ("Beyoncé", "Beyonce"),
            ("Simon & Garfunkel", "Simon and Garfunkel"),
            ("The Police", "Police"),
            ("Static-X", "Static‐X"),
            ("Nightmare", "Nightmare [Explicit]"),
        ]
        for a, b in same:
            self.assertEqual(qw.normalize(a), qw.normalize(b), (a, b))

    def test_versions_stay_apart(self):
        different = [
            ("Weak and Powerless", "Weak and Powerless (Tilling My Grave remix)"),
            ("3 Libras", "3 Libras (acoustic)"),
            ("Rosemary", "Rosemary (Live)"),
        ]
        for a, b in different:
            self.assertNotEqual(qw.normalize(a), qw.normalize(b), (a, b))

    def test_other_scripts_survive(self):
        self.assertEqual(qw.normalize("Судно (Борис Рыжий)"), "судно борис рыжии")
        self.assertTrue(qw.normalize("Молчат Дома"))

    def test_artist_feat_tail(self):
        self.assertEqual(qw.normalize("Kanye West feat. Jay-Z"), qw.normalize("Kanye West"))

    def test_keys(self):
        self.assertEqual(qw.key("Kansas", "Dust in the Wind"), "kansas\x1fdust in the wind")
        self.assertEqual(qw.key("", "Dust in the Wind"), "")
        unique = qw.unique_unless_known(lambda obj: "")
        a, b = object(), object()
        self.assertNotEqual(unique(a), unique(b))

    def test_quality(self):
        flac = {"format": "FLAC", "bitrate": 100000}
        mp3 = {"format": "MP3", "bitrate": 320000}
        self.assertTrue(qw.at_least_as_good(flac, mp3))
        self.assertFalse(qw.at_least_as_good(mp3, flac))
        self.assertTrue(qw.at_least_as_good({"format": "MP3", "bitrate": 320000}, mp3))
        self.assertFalse(qw.at_least_as_good({"format": "MP3", "bitrate": 192000}, mp3))

    def test_resolve_upgrade(self):
        key = lambda item, keys: item["k"]
        old = [{"k": "a", "format": "MP3", "bitrate": 320000}, {"k": "b", "format": "FLAC", "bitrate": 900000}]
        new = [
            {"k": "a", "format": "FLAC", "bitrate": 100000},  # lossless beats the MP3
            {"k": "b", "format": "MP3", "bitrate": 320000},   # lossy loses to the FLAC
            {"k": "c", "format": "MP3", "bitrate": 128000},   # nothing to compare: kept
        ]
        kept, superseded = qw.resolve_upgrade(new, old, [], key)
        self.assertEqual([i["k"] for i in kept], ["a", "c"])
        self.assertEqual([i["k"] for i in superseded], ["a"])

    def test_library_relative(self):
        self.assertEqual(qw.library_relative(b"/music/A/B/1.flac", "/music"), "A/B/1.flac")
        self.assertIsNone(qw.library_relative("/mnt/media/x.flac", "/music"))

    def test_free_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "a.flac")
            self.assertEqual(qw.free_path(path), path)
            open(path, "w").close()
            self.assertEqual(qw.free_path(path), os.path.join(tmp, "a (2).flac"))


class Plugin(unittest.TestCase):
    def test_registers(self):
        import beets
        from beets.plugins import BeetsPlugin
        beets.config.read(user=False, defaults=True)
        self.assertTrue(issubclass(qw.QualityWins, BeetsPlugin))
        plugin = qw.QualityWins()
        self.assertIn("qw_itemkey", plugin.template_fields)
        self.assertIn("qw_albumkey", plugin.album_template_fields)


JOURNAL = r'''time=2026-11-29T17:44:20.406-05:00 level=INFO msg="[monitor] file downloaded successfully" service=slskd file=@@ggpvp\Musique\Gnarls_Barkley-St._Elsewhere-CD-FLAC-2006-FATHEAD\02-gnarls_barkley-crazy.flac
time=2026-11-29T17:44:21.462-05:00 level=INFO msg="[monitor] file downloaded successfully" service=slskd file="Music\\Fall Out Boy\\From Under the Cork Tree\\04 - Sugar, We're Goin' Down.flac"
time=2026-11-29T17:44:22.519-05:00 level=INFO msg="[monitor] download errored" service=slskd title="War Pigs / Luke’s Wall"
time=2026-11-29T17:54:17.209-05:00 level=INFO msg="[monitor] Finished" service=slskd "downloaded files"=32 "total tracks"=50
'''

MOUNTS = """10.0.0.20:/mnt/Main/Media /mnt/media nfs4 rw,relatime 0 0
10.0.0.20:/mnt/Main/Media/music /music nfs4 rw,relatime 0 0
/dev/sda3 / ext4 rw 0 0
"""


class Ingest(unittest.TestCase):
    def test_fstype(self):
        self.assertEqual(ingest.fstype_of("/music", MOUNTS), "nfs4")
        self.assertEqual(ingest.fstype_of("/music/A", MOUNTS), "nfs4")
        self.assertEqual(ingest.fstype_of("/musical", MOUNTS), "ext4")
        self.assertEqual(ingest.fstype_of("/var/lib", MOUNTS), "ext4")

    def test_explo_names(self):
        self.assertEqual(ingest.explo_names(JOURNAL), {
            "02-gnarls_barkley-crazy.flac",
            "04 - Sugar, We're Goin' Down.flac",
        })

    def test_partial(self):
        for name in (".02 - x.flac.abc123", "x.flac.part", "x.FLAC.incomplete", "x.tmp"):
            self.assertTrue(ingest.is_partial(name), name)
        self.assertFalse(ingest.is_partial("02 - x.flac"))

    def test_plan(self):
        now, settle = 10_000.0, 900
        old, fresh = now - 2000, now - 10
        groups = {
            "Dark Side of the Moon": [("01 Speak to Me.flac", old), ("02 Breathe.flac", old), ("cover.jpg", old)],
            "Still Arriving": [("01 a.flac", old), ("02 b.flac", fresh)],
            "Still Arriving With Explo": [("01 a.flac", old), ("02 crazy.flac", old), ("03 c.flac.part", old)],
            "Single Folder": [("04 - Sugar.flac", old), ("folder.jpg", old)],
            "Two From Explo": [("01 x.flac", old), ("02 y.flac", old)],
            "Books": [("book.epub", old)],
            "": [("loose.mp3", old), ("notes.pdf", old), ("new.mp3", fresh)],
        }
        explo = {"02 crazy.flac", "01 x.flac", "02 y.flac"}
        batches = ingest.plan(groups, now, settle, explo)
        self.assertIn(("album", "Dark Side of the Moon", ["01 Speak to Me.flac", "02 Breathe.flac", "cover.jpg"]), batches)
        self.assertFalse([b for b in batches if b[1] == "Still Arriving"])
        self.assertEqual([b for b in batches if b[1] == "Still Arriving With Explo"],
                         [("single", "Still Arriving With Explo", ["02 crazy.flac"])])
        self.assertIn(("single", "Single Folder", ["04 - Sugar.flac", "folder.jpg"]), batches)
        self.assertIn(("single", "Two From Explo", ["01 x.flac", "02 y.flac"]), batches)
        self.assertIn(("other", "Books", ["book.epub"]), batches)
        self.assertIn(("single", "", ["loose.mp3"]), batches)
        self.assertIn(("other", "", ["notes.pdf"]), batches)
        self.assertFalse([b for b in batches if "new.mp3" in b[2]])

    def test_import_log(self):
        lines = [
            "import started Sun Nov 29 17:00:00 2026",
            "skip /var/lib/music-ingest/runs/r/albums/Unknown",
            "duplicate-skip /var/lib/music-ingest/runs/r/singles/x/a.flac",
            "duplicate-keep /var/lib/music-ingest/runs/r/albums/Partial",
            "something else",
        ]
        entries = ingest.parse_import_log(lines)
        self.assertEqual([s for s, _ in entries], ["skip", "duplicate-skip", "duplicate-keep"])
        base = "/var/lib/music-ingest/runs/r"
        self.assertEqual(ingest.leftover_reason(f"{base}/albums/Unknown/01.flac", entries, []), "unmatched")
        self.assertEqual(ingest.leftover_reason(f"{base}/singles/x/a.flac", entries, []), "skipped")
        self.assertEqual(ingest.leftover_reason(f"{base}/albums/Partial/03.flac", entries, []), "skipped")
        decided = [{"action": "skipped", "path": f"{base}/singles/y/b.flac"}]
        self.assertEqual(ingest.leftover_reason(f"{base}/singles/y/b.flac", entries, decided), "skipped")
        self.assertEqual(ingest.leftover_reason(f"{base}/albums/Unknown Two/01.flac", entries, []), "unmatched")

    def test_move_without_chmod(self):
        """Across filesystems, a move must work where chmod is refused (the
        NAS's ACL dataset), and keep the file's mtime."""
        real_chmod, real_copystat = os.chmod, ingest.shutil.copystat

        def refuse(*args, **kwargs):
            raise PermissionError(1, "Operation not permitted")

        real_rename = os.rename
        def cross_device(src, dst, *args, **kwargs):
            raise OSError(18, "Invalid cross-device link")

        with tempfile.TemporaryDirectory() as tmp:
            src = pathlib.Path(tmp, "in", "a.flac")
            src.parent.mkdir()
            src.write_bytes(b"audio")
            os.utime(src, (1_000_000, 1_000_000))
            os.chmod, ingest.shutil.copystat, os.rename = refuse, refuse, cross_device
            try:
                dest = ingest.move(src, pathlib.Path(tmp, "out", "a.flac"))
            finally:
                os.chmod, ingest.shutil.copystat, os.rename = real_chmod, real_copystat, real_rename
            self.assertEqual(dest.read_bytes(), b"audio")
            self.assertFalse(src.exists())
            self.assertEqual(int(dest.stat().st_mtime), 1_000_000)

    def test_free_path_and_summary(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp, "a.flac")
            path.touch()
            self.assertEqual(ingest.free_path(path).name, "a (2).flac")
        report = {"imported": 3, "replaced": 1, "unmatched": 2, "skipped": 0, "corrupt": 0, "other": 0}
        self.assertEqual(ingest.summary(report), "3 filed, 1 replaced, 2 unmatched")

    def test_prune_empty(self):
        """Settled empty folders go in one pass, a chain of them included;
        fresh ones, full ones and the root itself stay."""
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp, "music-review")
            chain = root / "unmatched" / "2026-12-07_004742" / "Album"
            fresh = root / "skipped" / "2026-12-07_010000"
            full = root / "corrupt" / "2026-12-01_013926"
            for folder in (chain, fresh, full):
                folder.mkdir(parents=True)
            (full / "a.flac").write_bytes(b"audio")
            for folder in (chain, chain.parent, chain.parent.parent, root / "skipped", full, full.parent):
                os.utime(folder, (1_000, 1_000))
            now = fresh.stat().st_mtime + 60
            ingest.prune_empty(root, now, 600)
            left = sorted(p.relative_to(root).as_posix() for p in root.rglob("*"))
            self.assertEqual(left, ["corrupt", "corrupt/2026-12-01_013926", "corrupt/2026-12-01_013926/a.flac",
                                    "skipped", "skipped/2026-12-07_010000"])
            self.assertTrue(root.is_dir())

    def test_prune_runs(self):
        """An old run with only its report, and empty folders, goes. A fresh
        one stays, and so does a failed one, which keeps its files and has
        no report."""
        day = 86400
        with tempfile.TemporaryDirectory() as tmp:
            runs = pathlib.Path(tmp, "runs")
            for name in ("old", "fresh", "failed", "old-with-files"):
                (runs / name).mkdir(parents=True)
            for name in ("old", "fresh", "old-with-files"):
                (runs / name / "report.json").write_text("{}")
            (runs / "old" / "singles" / "Album").mkdir(parents=True)
            (runs / "failed" / "albums").mkdir()
            (runs / "failed" / "albums" / "a.flac").write_bytes(b"audio")
            (runs / "old-with-files" / "albums").mkdir()
            (runs / "old-with-files" / "albums" / "a.flac").write_bytes(b"audio")
            now = (runs / "fresh" / "report.json").stat().st_mtime
            for name in ("old", "old-with-files"):
                os.utime(runs / name / "report.json", (now - 31 * day, now - 31 * day))
            os.utime(runs / "failed", (now - 31 * day, now - 31 * day))
            ingest.prune_runs(runs, now, 30 * day)
            self.assertEqual(sorted(p.name for p in runs.iterdir()), ["failed", "fresh", "old-with-files"])


if __name__ == "__main__":
    unittest.main(argv=[sys.argv[0]], verbosity=2)

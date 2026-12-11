"""Karaoke's look: themes and what's behind the words on the TV, finding a song's music video and cover, and singers
without a mic on tonight's leaderboard.

Run:  /opt/homebrew/bin/python3.12 -m unittest tests.test_karaoke_look -v
Uses throwaway folders; nothing else is touched.
"""
import importlib.util, os, sys, tempfile, unittest
from pathlib import Path

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)


class Look(unittest.TestCase):
    def test_auto_picks_video_then_cover_then_theme(self):
        import tvcast
        r = tvcast.resolve_look
        self.assertEqual(r({"bg": "auto", "video": "/v.mp4", "cover": "/c.jpg"})["bg"], "video")
        self.assertEqual(r({"bg": "auto", "cover": "/c.jpg"})["bg"], "cover")
        self.assertEqual(r({"bg": "auto"})["bg"], "theme")
        self.assertEqual(r({"bg": "video", "cover": "/c.jpg"})["bg"], "cover")      # no video: falls back like Auto
        self.assertEqual(r({"bg": "viz"})["bg"], "viz")
        self.assertEqual(r({"bg": "plain"})["bg"], "plain")
        self.assertEqual(r({"theme": "nope", "bg": "nope"})["theme"], "neon")        # Neon night is the default
        self.assertEqual(r(None)["bg"], "theme")

    def test_frames_follow_the_theme(self):
        import tvcast
        L = [(1.0, "A made-up line"), (4.0, "Another made-up line")]
        for th in tvcast.THEMES:
            items = tvcast.frame_items(L, (0, 0.5), "Song", "Band", None, {"theme": th, "bg": "theme"})
            cur = [x for x in items if x.get("wipe") is not None][0]
            self.assertEqual(cur["hi"], tvcast._rgba(tvcast.THEMES[th]["hi"]))
            if th in ("neon", "stage"): self.assertTrue(any(x["t"] in ("grad", "glow") for x in items), th)    # calm, arcade: flat
        plain = tvcast.frame_items(L, (0, 0.5), "Song", "Band", None, {"theme": "neon", "bg": "plain"})
        self.assertFalse(any(x["t"] in ("grad", "glow", "image") for x in plain))
        veil = tvcast.frame_items(L, (0, 0.5), "Song", "Band", None, {"theme": "neon", "bg": "video"})
        self.assertTrue(any(x["t"] == "box" for x in veil))


    def test_the_songs_cover_shows_with_every_look(self):
        import tvcast
        cv = os.path.join(tempfile.mkdtemp(prefix="ark-look-cover-"), "cover.jpg"); open(cv, "wb").write(b"x")
        L = [(1.0, "A made-up line"), (4.0, "Another made-up line")]
        for bg in ("theme", "video", "viz", "plain"):
            look = tvcast.resolve_look({"theme": "neon", "bg": bg, "cover": cv, "video": "/v.mp4" if bg == "video" else None})
            card = tvcast.frame_items(L, (-1, 0), "Song", "Band", None, look)
            song = tvcast.frame_items(L, (0, 0.5), "Song", "Band", None, look)
            big = [x for x in card if x["t"] == "image" and x["path"] == cv]
            small = [x for x in song if x["t"] == "image" and x["path"] == cv]
            self.assertEqual(len(big), 1, bg); self.assertEqual(len(small), 1, bg)
            self.assertGreater(big[0]["w"], small[0]["w"])
            sung = [x for x in song if x.get("wipe") is not None][0]                    # never on the line being sung
            self.assertTrue(small[0]["y"] + small[0]["h"] < sung["y"] - 40, bg)


class Plugin(unittest.TestCase):
    """The karaoke plugin's server part, with a stand-in for Arkstead's plugin api."""
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="ark-look-test-")
        spec = importlib.util.spec_from_file_location("karaoke_plugin_t", os.path.join(HERE, "plugins/karaoke.arkplugin/plugin.py"))
        mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)
        self.get, self.post = {}, {}
        api = type("Api", (), {"own_dir": self.dir, "get": lambda _s, n, f: self.get.__setitem__(n, f), "post": lambda _s, n, f: self.post.__setitem__(n, f)})()
        mod.register(api)

    def test_look_settings_are_kept_and_checked(self):
        self.post["settings"]({"theme": "arcade", "bg": "viz", "chars": {"arcade": False}, "sound": True})
        st = self.get["settings"]({})
        self.assertEqual((st["theme"], st["bg"], st["chars"], st["sound"]), ("arcade", "viz", {"arcade": False}, True))
        self.post["settings"]({"theme": "<script>", "bg": "http://x"})                 # unknown values are ignored
        st = self.get["settings"]({})
        self.assertEqual((st["theme"], st["bg"]), ("arcade", "viz"))

    def test_singers_without_a_mic_reach_tonights_leaderboard(self):
        r = self.post["sung"]({"path": "Music/A/B/01 Song.flac", "title": "Song", "artist": "Band",
                                "singers": [{"name": "Mia", "color": "#ff5fa2", "avatar": {"c": "cat", "hue": 10, "acc": ["crown"]}, "cheers": 4},
                                            {"name": "", "color": "#000"}]})
        self.assertEqual(r["kept"], 1)                                                  # a singer needs a name
        t = self.get["tonight"]({})
        runs = t["runs"] if isinstance(t, dict) else t
        mia = [x for x in runs if x.get("singer") == "Mia"]
        self.assertEqual(len(mia), 1)
        self.assertTrue(mia[0]["sung"]); self.assertIsNone(mia[0]["score"]); self.assertEqual(mia[0]["cheers"], 4)
        self.assertEqual(self.get["runs"]({"path": "Music/A/B/01 Song.flac"}).get("runs", []), [])   # not a run to play back as a ghost


class MusicVideo(unittest.TestCase):
    def test_finds_the_songs_own_video_only(self):
        import plugins
        n = plugins._tnorm
        self.assertEqual(n("Neon Dreams (Official Video) [HD]"), "neon dreams")
        self.assertEqual(n("Don't Stop!"), "don t stop")


if __name__ == "__main__":
    unittest.main()


class PhoneFixes(unittest.TestCase):
    """What an iPhone showed: no way to end a song, a confusing add-singer pop-over, a floating mini player."""
    K = Path(__file__).resolve().parent.parent / "plugins" / "karaoke.arkplugin"
    UI = Path(__file__).resolve().parent.parent / "ui"

    def test_end_song_reaches_arkstead_player(self):
        page, js = (self.K / "page.html").read_text(), (self.K / "karaoke.js").read_text()
        self.assertIn('id="bEnd"', page)
        self.assertIn("ark.player.stop()", js)
        self.assertIn('stop: () => call("player", { do: "stop" })', (self.UI / "plugin-kit.js").read_text())
        self.assertIn('a.do === "stop"', (self.UI / "index.html").read_text())

    def test_singer_forms_are_sheets_with_a_big_button(self):
        js = (self.K / "karaoke.js").read_text()
        self.assertIn('title: "Add a singer", done: "Add singer"', js)
        self.assertIn('done: "Done"', js)

    def test_no_zoom_and_no_strip_without_a_mic(self):
        page, js = (self.K / "page.html").read_text(), (self.K / "karaoke.js").read_text()
        import re
        for m in re.finditer(r"#(pop|pick) input \{[^}]*\}", page):
            self.assertIn("font-size: 16px", m.group(0))   # iPhone zooms the page in on smaller text fields
        self.assertIn("singers.some(g => !g.nomic)", js)

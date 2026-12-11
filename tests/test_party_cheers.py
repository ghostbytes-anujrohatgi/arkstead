"""Karaoke cheers: people who join to cheer (no song) can make the characters dance, pop a saying up, and more.

Run:  /opt/homebrew/bin/python3.12 -m unittest tests.test_party_cheers -v
Uses a throwaway archive folder; nothing else is touched.
"""
import os, sys, tempfile, unittest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp(prefix="ark-cheer-test-")
sys.path.insert(0, HERE)
party = None          # imported in setUpClass, so loading this file changes nothing for the other test files

NO_SONG = lambda p: (_ for _ in ()).throw(ValueError("no"))


class Cheers(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        global party
        os.environ.setdefault("ARKSTEAD_ARCHIVE", os.path.join(TMP, "archive"))
        os.environ.setdefault("ARKSTEAD_DATA", os.path.join(TMP, "data"))
        import party as p
        party = p
        party.ARCHIVE = os.path.join(TMP, "archive")       # whatever paths says, this test writes only here
        os.makedirs(party.ARCHIVE, exist_ok=True)

    def setUp(self):
        party._mem.update(pid="karaoke", d=None)
        party._cheers.clear(); party._last_cheer.clear(); party._results.clear()
        try: os.remove(party._file("karaoke"))
        except FileNotFoundError: pass
        party.start("karaoke", lambda: {"id": "p1", "token": "t1"})
        party.guest("mia", "hello", {"name": "Mia", "cheer_only": True, "av": {"c": "bunny", "hue": 400, "acc": ["crown", 5]}}, NO_SONG)

    def test_cheer_only_guest_and_avatar(self):
        v = party.view(key="mia")
        self.assertTrue(v["me"]["cheer_only"])
        self.assertEqual(v["cheer"]["kinds"], list(party.CHEER_KINDS))
        g = party._load()["guests"]["mia"]
        self.assertEqual(g["av"], {"c": "bunny", "hue": 40, "acc": ["crown"]})
        host = party.view(key="host", host=True)
        self.assertEqual(host["guests"][0]["cheer_only"], True)

    def test_cheer_reaches_the_host_and_is_rate_limited(self):
        r = party.guest("mia", "cheer", {"kind": "dance"}, NO_SONG)
        self.assertTrue(r["ok"])
        with self.assertRaises(PermissionError): party.guest("mia", "cheer", {"kind": "hearts"}, NO_SONG)
        c = party.view(key="host", host=True)["cheers"]
        self.assertEqual([x["kind"] for x in c], ["dance"])
        self.assertEqual(c[0]["name"], "Mia"); self.assertEqual(c[0]["av"]["c"], "bunny")
        party._last_cheer["mia"] -= 10                      # 3 s later
        party.guest("mia", "cheer", {"kind": "hearts"}, NO_SONG)
        self.assertEqual(len(party.view(key="host", host=True)["cheers"]), 2)

    def test_sayings_only_from_the_list(self):
        party.guest("mia", "cheer", {"kind": "say", "say": 1}, NO_SONG)
        self.assertEqual(party._cheers[-1]["say"], party.SAYINGS[1])
        party._last_cheer.clear()
        with self.assertRaises(ValueError): party.guest("mia", "cheer", {"kind": "say", "say": "anything I like"}, NO_SONG)
        with self.assertRaises(ValueError): party.guest("mia", "cheer", {"kind": "say", "say": 99}, NO_SONG)
        with self.assertRaises(ValueError): party.guest("mia", "cheer", {"kind": "fireworks"}, NO_SONG)

    def test_host_turns_cheers_off(self):
        log = lambda *a: "d1"
        party.host("settings", {"cheer_off": ["clap", "nonsense"]}, NO_SONG, log)
        self.assertEqual(party._load()["settings"]["cheer_off"], ["clap"])
        with self.assertRaises(PermissionError): party.guest("mia", "cheer", {"kind": "clap"}, NO_SONG)
        party.host("settings", {"cheers": False}, NO_SONG, log)
        with self.assertRaises(PermissionError): party.guest("mia", "cheer", {"kind": "dance"}, NO_SONG)
        self.assertFalse(party.view(key="mia")["cheer"]["on"])

    def test_cheers_are_not_kept(self):
        party.guest("mia", "cheer", {"kind": "confetti"}, NO_SONG)
        with open(party._file("karaoke")) as f: self.assertNotIn("confetti", f.read())
        party.end(lambda pid: None)
        self.assertEqual(party._cheers, [])

    def test_after_your_song_and_queue_characters(self):
        log = lambda *a: "d1"
        song = lambda p: {"path": p, "title": "Test song", "artist": "Nobody", "secs": 200}
        party.guest("mia", "add", {"path": "Music/a.flac"}, song)
        v = party.view(key="host", host=True)
        self.assertEqual(v["queue"][0]["av"]["c"], "bunny")            # the guest's character shows on their song
        self.assertEqual(party.overlay()["avs"][0]["c"], "bunny")
        party.host("next", {}, song, log)                              # Mia's song is on
        eid = party.view(key="host", host=True)["now"]["id"]
        self.assertTrue(party.view(key="mia")["now"]["mine"])
        party.host("next", {}, song, log)                              # and over: it's in done
        self.assertEqual(party.host("result", {"id": eid, "points": 24310.4, "grade": "A", "badge": "Best score so far tonight"}, song, log), {"ok": True})
        last = party.view(key="mia")["me"]["last"]
        self.assertEqual((last["points"], last["grade"], last["badge"], last["title"]), (24310, "A", "Best score so far tonight", "Test song"))
        self.assertNotIn("last", party.view(key="someone-else").get("me", {}))
        self.assertEqual(party.host("result", {"id": "nope", "points": 1}, song, log), {"ok": False})
        party.end(lambda pid: None)
        self.assertEqual(party._results, {})

    def test_name_first(self):
        party.guest("anon", "hello", {}, NO_SONG)
        with self.assertRaises(ValueError): party.guest("anon", "cheer", {"kind": "dance"}, NO_SONG)


if __name__ == "__main__":
    unittest.main()

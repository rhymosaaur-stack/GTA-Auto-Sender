"""Offline test: fake clips -> clip_feeder -> equal split across channels -> autopost --dry. Sends nothing, needs no keys.
Run:  python -m unittest discover -s tests -p "test_*.py"
"""
import collections, datetime as dt, json, os, shutil, subprocess, sys, tempfile, time, unittest

KIT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# Stand-in for the GTA Auto Clipper's sources.py (same API: load_sources, check_source, SourceNotAuthorized).
SOURCES_STUB = """
import json, os
class SourceNotAuthorized(Exception):
    pass
def load_sources(path=None):
    path = path or os.environ.get("GTA_AUTHORIZED_SOURCES") or os.path.join(os.path.dirname(__file__), "authorized_sources.json")
    if not os.path.isfile(path):
        return {}
    return {e["channel_id"]: e for e in json.load(open(path))["sources"]}
def check_source(key, sources, platform=None, today=None):
    if not key or key not in sources:
        raise SourceNotAuthorized(f"{key} is not in the authorized-sources list")
    if platform and platform not in sources[key]["platforms"]:
        raise SourceNotAuthorized(f"{key}: permission does not cover {platform}")
    return sources[key]
"""
OK_SRC = "UC_ok"


class SenderTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        for f in ("common.py", "clip_feeder.py", "autopost.py"):
            shutil.copy(os.path.join(KIT, f), self.tmp)
        os.makedirs(os.path.join(self.tmp, "config")); self.out = os.path.join(self.tmp, "clips"); os.makedirs(self.out)
        chans = {f"c{i}": {"key_env": "K", "youtube_account_id": "PASTE", "instagram_account_id": "PASTE",
                           "youtube_per_hour": 12, "instagram_per_hour": 2} for i in (1, 2, 3)}
        cfg = {"utc_offset": "+00:00", "feeder": {"clipper_output": self.out, "lookahead_hours": 2,
               "titles": ["t"], "hashtags": ["#a"]}, "channels": chans}
        open(os.path.join(self.tmp, "sources.py"), "w").write(SOURCES_STUB)   # clipper_dir = parent of clips/
        self.set_sources({OK_SRC: ["youtube", "instagram"]})
        # a BOM on purpose: must not crash (PowerShell writes one by default)
        open(os.path.join(self.tmp, "config", "channels.json"), "w", encoding="utf-8-sig").write(json.dumps(cfg))
        for n in range(9):
            name = f"gta-{n}"
            open(os.path.join(self.out, name + ".mp4"), "wb").write(b"x" * 100)
            json.dump({"video": name + ".mp4", "score": 5 - n * 0.1, "gameplay_confirmed": True, "credit": "Streamer",
                       "source_channel_id": OK_SRC},
                      open(os.path.join(self.out, name + ".json"), "w"))
            old = time.time() - 600; os.utime(os.path.join(self.out, name + ".mp4"), (old, old))
        # a test clip, a non-gameplay clip and a vetoed clip must never be fed
        for name, extra in (("test-1", {"test": True}), ("menu-1", {"gameplay_confirmed": False}), ("bad-1", {})):
            open(os.path.join(self.out, name + ".mp4"), "wb").write(b"x"); old = time.time() - 600
            os.utime(os.path.join(self.out, name + ".mp4"), (old, old))
            json.dump({"video": name + ".mp4", "score": 9, "gameplay_confirmed": True, "source_channel_id": OK_SRC, **extra},
                      open(os.path.join(self.out, name + ".json"), "w"))
        open(os.path.join(self.out, "bad-1.bad"), "w").write("facecam visible")

    def set_sources(self, allowed):
        json.dump({"sources": [{"channel_id": k, "credit": "@c", "platforms": v} for k, v in allowed.items()]},
                  open(os.path.join(self.tmp, "authorized_sources.json"), "w"))

    def add_clip(self, name, **meta):
        open(os.path.join(self.out, name + ".mp4"), "wb").write(b"x"); old = time.time() - 600
        os.utime(os.path.join(self.out, name + ".mp4"), (old, old))
        json.dump({"video": name + ".mp4", "score": 9, "gameplay_confirmed": True, **meta},
                  open(os.path.join(self.out, name + ".json"), "w"))

    def ready_metas(self):
        out = []
        for c in ("c1", "c2", "c3"):
            d = os.path.join(self.tmp, "queue", c, "ready")
            for f in (os.listdir(d) if os.path.isdir(d) else []):
                if f.endswith(".json"):
                    out.append((c, f, json.load(open(os.path.join(d, f), encoding="utf-8"))))
        return out

    def run_py(self, *args):
        env = {k: v for k, v in os.environ.items() if k != "GTA_AUTHORIZED_SOURCES"}
        env["HTTPS_PROXY"] = env["HTTP_PROXY"] = "http://127.0.0.1:9"   # any accidental API call fails fast, offline
        return subprocess.run([sys.executable, *args], cwd=self.tmp, capture_output=True, text=True, timeout=120, env=env)

    def test_equal_split_and_vetoes(self):
        r = self.run_py("clip_feeder.py"); self.assertEqual(r.returncode, 0, r.stderr)
        counts = collections.Counter()
        for c in ("c1", "c2", "c3"):
            d = os.path.join(self.tmp, "queue", c, "ready")
            counts[c] = len([f for f in os.listdir(d) if f.endswith(".mp4")]) if os.path.isdir(d) else 0
        self.assertEqual(sum(counts.values()), 9, counts)
        self.assertEqual(set(counts.values()), {3}, f"unequal split: {counts}")
        fed = json.load(open(os.path.join(self.tmp, "queue", "clip_feeder.json")))["fed"]
        for name in ("test-1", "menu-1"):
            self.assertNotIn(name, fed)
        self.assertEqual(fed["bad-1"], "vetoed")

    def test_youtube_daily_cap_sends_surplus_to_instagram(self):
        # 1 channel, 12 YouTube slots an hour, cap 2 a day: only 2 clips may go to YouTube, the rest Instagram-only
        cfgp = os.path.join(self.tmp, "config", "channels.json")
        cfg = json.loads(open(cfgp, encoding="utf-8-sig").read())
        cfg["channels"] = {"c1": {**cfg["channels"]["c1"], "youtube_per_day": 2, "instagram_per_day": 3}}
        open(cfgp, "w", encoding="utf-8").write(json.dumps(cfg))
        self.run_py("clip_feeder.py")
        yt = ig = 0
        d = os.path.join(self.tmp, "queue", "c1", "ready")
        for f in os.listdir(d):
            if f.endswith(".json"):
                pl = json.load(open(os.path.join(d, f), encoding="utf-8"))["platforms"]
                yt += "youtube" in pl; ig += "instagram" in pl
        self.assertEqual(yt, 2); self.assertEqual(ig, 3)

    def test_clips_from_unlisted_or_unknown_sources_are_never_fed(self):
        self.add_clip("old-1")                                   # made before the check: no source id
        self.add_clip("stranger-1", source_channel_id="UC_stranger")
        r = self.run_py("clip_feeder.py"); self.assertEqual(r.returncode, 0, r.stderr)
        state = json.load(open(os.path.join(self.tmp, "queue", "clip_feeder.json")))
        self.assertEqual(state["fed"]["old-1"], "no-source-id")
        self.assertNotIn("stranger-1", state["fed"])
        self.assertIn("stranger-1", state["not_authorized"])
        self.assertTrue(all(m["source_channel_id"] == OK_SRC for _, _, m in self.ready_metas()))

    def test_source_added_later_is_fed_on_the_next_run(self):
        self.add_clip("later-1", source_channel_id="UC_later")
        self.run_py("clip_feeder.py")
        self.set_sources({OK_SRC: ["youtube", "instagram"], "UC_later": ["youtube"]})
        self.run_py("clip_feeder.py")
        self.assertIn("later-1", json.load(open(os.path.join(self.tmp, "queue", "clip_feeder.json")))["fed"])

    def test_youtube_only_permission_never_books_instagram(self):
        self.set_sources({OK_SRC: ["youtube"]})
        self.run_py("clip_feeder.py")
        metas = self.ready_metas()
        self.assertTrue(metas)
        self.assertTrue(all(m["platforms"] == ["youtube"] for _, _, m in metas))

    def test_feeder_refuses_to_run_without_the_clippers_sources_module(self):
        os.remove(os.path.join(self.tmp, "sources.py"))
        r = self.run_py("clip_feeder.py")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("sources.py", r.stderr)

    def test_autopost_holds_a_queued_clip_whose_permission_was_removed(self):
        self.run_py("clip_feeder.py")
        cfgp = os.path.join(self.tmp, "config", "channels.json")
        cfg = json.loads(open(cfgp, encoding="utf-8-sig").read())
        for ch in cfg["channels"].values():
            ch["youtube_account_id"], ch["instagram_account_id"] = "acc-yt", "acc-ig"
        open(cfgp, "w", encoding="utf-8").write(json.dumps(cfg))
        open(os.path.join(self.tmp, ".env"), "w").write("K=dummy\n")
        for c in ("c1", "c2", "c3"):                              # ready files must look fully copied
            d = os.path.join(self.tmp, "queue", c, "ready")
            for f in os.listdir(d):
                old = time.time() - 600; os.utime(os.path.join(d, f), (old, old))
        self.set_sources({})                                     # permission withdrawn after feeding
        r = self.run_py("autopost.py")
        self.assertIn("HELD", r.stdout)
        self.assertNotIn("OK ", r.stdout)
        metas = self.ready_metas()
        self.assertTrue(metas)
        self.assertTrue(all(m.get("hold") and "not in the authorized" in m["hold_reason"] for _, _, m in metas))

    def test_example_config_is_valid_json(self):
        json.load(open(os.path.join(KIT, "config", "channels.example.json"), encoding="utf-8"))

    def test_autopost_dry_runs_clean(self):
        self.run_py("clip_feeder.py")
        r = self.run_py("autopost.py", "--dry"); self.assertEqual(r.returncode, 0, r.stdout + r.stderr)


if __name__ == "__main__":
    unittest.main()

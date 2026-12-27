"""Self-tests. No internet: online services are replaced by made-up answers in the same format."""
import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
_tmp = tempfile.TemporaryDirectory()
os.environ["NEPAL_DB"] = str(Path(_tmp.name) / "test.db")
for k in ("STORAGE_FOLDER", "YOUTUBE_API_KEY", "MAPILLARY_TOKEN", "CLAUDE_API_KEY"):
    os.environ.pop(k, None)

from nepalmap import agent, db, geo, hashtags, inbox, locator, matcher, mvt, net, problems, roads, route, server, sources, storage, street, visual  # noqa: E402

# A small made-up street grid in the middle of Kathmandu.
X, Y, D = 85.3200, 27.7100, 0.002
NODES = {10 * r + c: (X + c * D, Y + r * D) for r in range(3) for c in range(3)}


def way(i, nodes, **tags):
    return {"type": "way", "id": i, "nodes": nodes, "tags": tags,
            "geometry": [{"lon": NODES[n][0], "lat": NODES[n][1]} for n in nodes]}


BASE = [
    way(1, [0, 1, 2], highway="primary", name="Test Marg", ref="NH99"),
    way(2, [0, 10, 20], highway="residential", name="Left Street"),
    way(3, [20, 21, 22], highway="residential", name="Top Street", oneway="yes"),
    way(4, [2, 12, 22], highway="residential"),
    {"type": "node", "id": 900, "lon": X + D, "lat": Y + D, "tags": {"place": "neighbourhood", "name": "Testtole"}},
    {"type": "way", "id": 901, "nodes": [], "center": {"lon": X, "lat": Y + 2 * D},
     "tags": {"tourism": "attraction", "name": "Example Stupa"}},
    way(5, [0, 1], highway="proposed"),
]
CELL = [(int(X / roads.CELL), int(Y / roads.CELL))]


def fake_web(url, params=None, form=None, **kw):
    fake_web.calls.append((url, params))
    if "commons" in url:
        if params["generator"] == "search":
            return {"query": {"pages": [commons_page(3, "Bhaktapur Durbar Square evening.jpg", None),
                                        commons_page(4, "Some unrelated picture.jpg", None)]}}
        return {"query": {"pages": [commons_page(1, "Test Marg traffic.jpg", (X + 0.5 * D, Y + 0.00005)),
                                    commons_page(2, "Clip.webm", (X, Y + D), "video/webm"),
                                    commons_page(5, "Leaflet.pdf", (X, Y), "application/pdf"),
                                    commons_page(6, "Far away.jpg", (77.2, 28.6))]}}
    if "wikipedia" in url:
        lang = url.split("//")[1][:2]
        return {"query": {"pages": [{"pageid": 7, "title": f"Example Stupa {lang}", "extract": "A <b>stupa</b>.",
                                     "fullurl": f"https://{lang}.wikipedia.org/wiki/Example",
                                     "coordinates": [{"lat": Y + 2 * D, "lon": X}]}]}}
    if "bsky" in url or "timelines/tag" in url:
        tag = params.get("tag") or url.rsplit("/", 1)[1]
        posts = [p for p in POSTS if tag.lower() in (t.lower() for t in hashtags.find(p[1]))]
        if "bsky" in url:
            return {"posts": [{"uri": f"at://x/{i}", "author": {"handle": "someone.example"}, "record": {"text": t, "createdAt": "2026-12-26T05:00:00Z"}}
                              for i, t in posts]}
        return []
    if "bipad" in url:
        return {"results": []}
    if "gdelt" in url:
        return {"articles": []}
    if "panoramax" in url:
        return {"features": PANORAMAX}
    raise net.NetError("not available in tests")


PANORAMAX = []
POSTS = []


def street_photo(i, lon, lat, heading, day):
    return {"id": i, "geometry": {"coordinates": [lon, lat]}, "assets": {"sd": {"href": f"https://pics.example/{i}.jpg"}},
            "properties": {"datetime": day + "T10:00:00Z", "view:azimuth": heading, "license": "CC-BY-SA-4.0"}, "providers": [{"name": "Tester"}]}


class FakeEyes:
    """Answers like an AI model would, from a table keyed by picture address."""
    model, can_see, answers = "test eyes", True, {}

    def look(self, pictures, it):
        return dict(dict(road=True, person=False, signs=[], clues="", problem="none", level=1, side=None, sure=0.9, note=""),
                    **self.answers.get(it["source_id"], {}))

    def choose(self, it, options):
        return None


def commons_page(i, title, at, mime="image/jpeg"):
    p = {"pageid": i, "title": "File:" + title, "imageinfo": [{
        "mime": mime, "descriptionurl": f"https://commons.wikimedia.org/wiki/File:{i}",
        "thumburl": f"https://upload.wikimedia.org/thumb/{i}.jpg",
        "extmetadata": {"Artist": {"value": '<a href="//x">A. Photographer</a>'}, "LicenseShortName": {"value": "CC BY-SA 4.0"},
                        "LicenseUrl": {"value": "https://creativecommons.org/licenses/by-sa/4.0"},
                        "ImageDescription": {"value": "<script>alert(1)</script>View"}}}]}
    if at:
        p["coordinates"] = [{"lon": at[0], "lat": at[1]}]
    return p


class Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sources.CONFIG = Path(_tmp.name) / "config.json"  # never touch your real settings
        cls.con = db.connect()
        roads.seed(cls.con)
        roads.store_overpass(cls.con, {"elements": BASE}, CELL)
        cls.real, net.get_json = net.get_json, fake_web
        sources.get_json = fake_web
        net.get_bytes = lambda url, *a, **k: ("image/jpeg", b"not a real picture")
        fake_web.calls = []

    def test_01_geometry(self):
        pts = [(85.1234567, 27.7654321), (-1.5, -2.25)]
        self.assertEqual(geo.unpack(geo.pack(pts)), pts)
        self.assertAlmostEqual(geo.dist_m(85, 27, 85, 28), 111195, delta=1)
        self.assertAlmostEqual(geo.snap(0.5, 0.1, [(0, 0), (1, 0)])[0], 11119, delta=5)
        self.assertEqual(geo.simplify([(0, 0), (5, 0.1), (10, 0)], 1), [(0, 0), (10, 0)])

    def test_02_starter(self):
        n = dict(self.con.execute("SELECT level, COUNT(*) FROM area GROUP BY level").fetchall())
        self.assertEqual((n["province"], n["district"]), (7, 77))
        chain = [a["name"] for a in roads.areas(self.con).chain(roads.areas(self.con).unit_at(83.985, 28.21))]
        self.assertEqual(chain, ["Pokhara", "Kaski", "Gandaki"])

    def test_03_network(self):
        cuts = {r["way_id"]: r["n"] for r in self.con.execute("SELECT way_id, COUNT(*) n FROM edge WHERE way_id>0 GROUP BY way_id")}
        self.assertEqual(cuts, {1: 1, 2: 1, 3: 1, 4: 1})  # "proposed" roads are left out
        # A later load that meets way 1 at node 1 must split it there and keep everything else.
        roads.store_overpass(self.con, {"elements": [BASE[0], way(6, [1, 11, 21], highway="path")]}, [])
        cuts = {r["way_id"]: r["n"] for r in self.con.execute("SELECT way_id, COUNT(*) n FROM edge WHERE way_id>0 GROUP BY way_id")}
        self.assertEqual((cuts[1], cuts[6]), (2, 1))
        # Loading the first area again must not lose that junction or duplicate anything.
        roads.store_overpass(self.con, {"elements": BASE}, CELL)
        self.assertEqual(self.con.execute("SELECT COUNT(*) FROM edge WHERE way_id=1").fetchone()[0], 2)
        r = self.con.execute("SELECT * FROM road WHERE ref='NH99'").fetchone()
        self.assertEqual(r["name"], "Test Marg")
        self.assertAlmostEqual(r["length_m"], geo.length_m([NODES[0], NODES[2]]), delta=0.1)

    def test_04_route(self):
        up = route.find(self.con, (X + 0.1 * D, Y + 2 * D), (X + 1.9 * D, Y + 2 * D))
        back = route.find(self.con, (X + 1.9 * D, Y + 2 * D), (X + 0.1 * D, Y + 2 * D))
        self.assertAlmostEqual(up["length_m"], 1.8 * geo.dist_m(0, Y, D, Y), delta=2)
        self.assertGreater(back["length_m"], up["length_m"] * 2)  # one-way: has to go around
        far = route.find(self.con, (85.32, 27.65), (83.98, 28.21))
        self.assertTrue(far["approx"] if far["found"] else far["why"])

    def test_05_matcher(self):
        g = matcher.gazetteer(self.con)
        self.assertEqual(matcher.tokens("Kāvré"), matcher.tokens("Kabhre"))
        self.assertEqual(g.search("Pokhra")[0]["name"], "Pokhara")
        best = matcher.rank(g, {"title": "Boats", "descr": "Phewa Lake, Pokhara, Kaski"}, weights=matcher.HAND_SET)[0]
        self.assertEqual(best[1]["name"], "Pokhara")
        self.assertGreater(best[0], matcher.AUTO)
        self.assertEqual(matcher.rank(g, {"title": "A temple by the river"}), [])
        kalika = matcher.rank(g, {"title": "Kalika"}, weights=matcher.HAND_SET)[0][0]
        self.assertLess(kalika, matcher.AUTO)  # several places share this name

    def test_06_learning(self):
        good = [[([1, .33, 1, 1, 1, 0, .8, 0], 1), ([1, .33, 0, .2, 0, 0, .3, 0], 0)] for _ in range(60)]
        w = matcher.fit(good)
        self.assertLess(matcher.evaluate(w, good)[1], matcher.evaluate(matcher.HAND_SET, good)[1])
        self.assertFalse(matcher.train(self.con)["trained"])  # too few examples: keeps the old weights

    def test_07_agent(self):
        a = agent.Agent(self.con, say=lambda m: None, eyes=None)
        rep = a.explore("Testtole", X + D, Y + D, 800)
        self.assertEqual(rep["problems"], [])
        rows = {r["source_id"]: r for r in self.con.execute("SELECT * FROM media WHERE source='Wikimedia Commons'")}
        self.assertEqual(rows["1"]["way_id"], 1)
        self.assertEqual(rows["2"]["kind"], "video")
        self.assertNotIn("5", rows)  # not a photo or video
        self.assertNotIn("6", rows)  # outside Nepal
        self.assertNotIn("4", rows)  # no place named
        self.assertIn("Bhaktapur", rows["3"]["why"])
        self.assertEqual(rows["1"]["author"], "A. Photographer")
        self.assertNotIn("<", rows["1"]["descr"])
        self.assertTrue(a.explore("Testtole", X + D, Y + D, 800)["skipped"])
        # A rejected match stays rejected.
        self.con.execute("UPDATE media SET status='rejected' WHERE source_id='1'")
        self.con.commit()
        a.explore("Testtole", X + D, Y + D, 800, force=True)
        self.assertEqual(self.con.execute("SELECT status FROM media WHERE source_id='1'").fetchone()[0], "rejected")

    def test_08_second_opinion(self):
        it = sources.item("Test", "x", "photo", "Kalika", "https://example.org/x")
        ranked = matcher.rank(matcher.gazetteer(self.con), it)
        eyes = FakeEyes()
        eyes.choose = lambda i, options: (2, 0.9)
        at = locator.locate(self.con, it, None, eyes)
        self.assertEqual((at["lon"], at["lat"]), (ranked[1][1]["lon"], ranked[1][1]["lat"]))
        eyes.choose = lambda i, options: (0, 0.9)
        self.assertIsNone(locator.locate(self.con, it, None, eyes))

    def test_11_sides(self):
        # Way 2 runs north from node 0. West of it is left, east is right.
        west = street.attach(self.con, X - 0.0001, Y + 0.001)
        self.assertEqual((west["way_id"], west["side"]), (2, "left"))
        self.assertAlmostEqual(west["pos_m"], 111, delta=1)
        self.assertEqual(street.attach(self.con, X + 0.0001, Y + 0.001)["side"], "right")
        self.assertIsNone(street.attach(self.con, X + 0.00001, Y + 0.001)["side"])  # too close to tell
        self.assertEqual(street.attach(self.con, X, Y + 0.001, heading=270)["side"], "left")  # camera pointed west
        self.assertEqual([street.look_of(h, 0) for h in (10, 90, 200, 280)], ["up", "right", "down", "left"])
        # Something on the left of a picture taken looking down the street is on the street's right.
        self.assertEqual([street.picture_side("left", h, 0) for h in (0, 180, 90)], ["left", "right", "right"])

    def test_12_walking(self):
        n = geo.length_m([NODES[0], NODES[20]])
        w, pos, sense, end = street.advance(self.con, 2, n - 10, 1, 30)  # off the end of way 2: nothing straight on
        self.assertEqual((w, round(pos), end), (2, round(n), True))
        w, pos, sense, end = street.advance(self.con, 2, 100, 1, -40)
        self.assertEqual((w, round(pos), sense, end), (2, 60, 1, False))  # backing up keeps you facing the same way
        names = {t["name"]: t["turn"] for t in street.turns(self.con, 2, n, 0)}
        self.assertEqual(names, {"Top Street": "right"})

    def test_13_street_view_and_problems(self):
        lon, lat = X, Y + 0.001  # on way 2, 111 m from its start
        PANORAMAX[:] = [street_photo("north", lon, lat, 2, "2026-11-01"), street_photo("south", lon, lat, 181, "2026-11-01"),
                        street_photo("west", lon, lat, 271, "2026-11-02"), street_photo("near-copy", lon, lat + 0.00002, 3, "2026-10-01")]
        FakeEyes.answers = {"north": dict(problem="potholes", level=2, side="left", sure=0.9), "west": dict(problem="construction", sure=0.4)}
        a = agent.Agent(self.con, say=lambda m: None, eyes=FakeEyes())
        a.explore("Left Street", lon, lat, 300, key="t13", force=True, since="2026-01-01")
        v = street.view(self.con, 2, 111, 1, server.media_brief)
        self.assertEqual([len(v["looks"][k]) for k in ("up", "down", "left")], [1, 1, 1])  # the near copy is left out
        back = street.view(self.con, 2, 111, -1, server.media_brief)
        self.assertEqual(back["looks"]["down"][0]["title"], "Street view")
        self.assertEqual(len(back["looks"]["right"]), 1)  # turned round: the west side is now on the right
        self.assertEqual([(p["kind"], p["side"]) for p in v["problems"]], [("potholes", "left")])
        self.assertEqual([p["side"] for p in back["problems"]], ["right"])
        flags = [r["flag"] for r in self.con.execute("SELECT flag FROM report WHERE kind='construction'")]
        self.assertEqual(flags, ["problem"])  # the AI wasn't sure, so a person decides
        # A newer picture of the same spot shows a good road: ask whether it's fixed.
        PANORAMAX[:] = [street_photo("north2", lon, lat, 2, "2026-12-01")]
        a.explore("Left Street", lon, lat, 300, key="t13", force=True, since="2026-11-15")
        r = self.con.execute("SELECT * FROM report WHERE flag='fixed'").fetchone()
        self.assertEqual((r["kind"], r["status"]), ("potholes", "review"))
        server.post_report(self.con, {"status": "accepted"}, r["id"])
        self.assertEqual(street.view(self.con, 2, 111, 1, server.media_brief)["problems"], [])

    def test_13b_newest_first(self):
        """A new picture takes the front place; the older one stays, one click away."""
        lon, lat = X, Y + 0.003  # on way 2, 334 m from its start
        a = agent.Agent(self.con, say=lambda m: None, eyes=None)
        PANORAMAX[:] = [street_photo("old", lon, lat, 2, "2025-05-01")]
        a.explore("Left Street", lon, lat, 300, key="t13b", force=True, since="2025-01-01")
        PANORAMAX[:] = [street_photo("new", lon, lat + 0.0001, 2, "2026-12-10")]  # 11 m further on
        a.explore("Left Street", lon, lat, 300, key="t13b", force=True, since="2025-06-01")
        up = street.view(self.con, 2, 333.6, 1, server.media_brief)["looks"]["up"]
        self.assertEqual([m["taken_at"] for m in up[:2]], ["2026-12-10", "2025-05-01"])
        PANORAMAX[:] = []

    def test_14_news(self):
        a = agent.Agent(self.con, say=lambda m: None, eyes=None)
        text = ("Traffic police said on Friday that the situation was improving. The Test Marg has been completely blocked by a landslide "
                "near Testtole in Kathmandu. A concert was held in Pokhara. Potholes have spread on a road in Kalika, residents say.")
        n = a.read_news(dict(title="Roads blocked", url="https://news.example/1", at="2026-12-20T08:00:00", text=text * 1 + " " * 600), "news.example")
        rows = self.con.execute("SELECT * FROM report WHERE url='https://news.example/1' ORDER BY id").fetchall()
        self.assertEqual(n, len(rows))
        slide = next(r for r in rows if r["kind"] == "landslide")
        self.assertEqual((slide["way_id"], slide["level"], slide["state"]), (1, 3, "open"))
        self.assertEqual(slide["status"], "auto")
        self.assertTrue(all(r["status"] == "review" for r in rows if r["kind"] == "potholes"))  # which Kalika?
        self.assertEqual(a.read_news(dict(title="Roads blocked", url="https://news.example/1", at=None, text=text), "x"), 0)  # read once
        # Later news says it's open again.
        a.read_news(dict(title="Road reopened", url="https://news.example/2", at="2026-12-21T08:00:00",
                         text="The landslide on Test Marg near Testtole in Kathmandu has been cleared and the road reopened." + " " * 600), "news.example")
        self.assertEqual(self.con.execute("SELECT state FROM report WHERE id=?", (slide["id"],)).fetchone()[0], "fixed")
        # Old news arriving late must not reopen it.
        a.read_news(dict(title="Road blocked", url="https://news.example/3", at="2026-12-19T08:00:00",
                         text="A landslide has blocked Test Marg near Testtole in Kathmandu." + " " * 600), "news.example")
        self.assertEqual(self.con.execute("SELECT state FROM report WHERE url='https://news.example/3'").fetchone()[0], "replaced")

    def test_15_words(self):
        self.assertEqual(problems.read("पृथ्वी राजमार्ग पहिरोका कारण पूर्ण रूपमा अवरुद्ध भएको छ।"), dict(kind="landslide", level=3, state="open"))
        self.assertEqual(problems.read("The road is yet to be reopened after the landslide.")["state"], "open")
        self.assertIsNone(problems.read("The minister said the budget was blocked."))
        self.assertEqual(matcher.rank(matcher.gazetteer(self.con), {"title": "पोखरामा सडक"})[0][1]["name"], "Pokhara")

    def test_16_picture_match(self):
        if not visual.ready():
            self.skipTest("OpenCV isn't installed")
        import cv2
        import numpy as np
        rnd = np.random.default_rng(1)

        def scene(seed):
            r, img = np.random.default_rng(seed), np.full((600, 800), 128, np.uint8)
            for _ in range(260):
                x, y, w, h = (int(v) for v in (r.integers(0, 760), r.integers(0, 560), r.integers(8, 90), r.integers(8, 70)))
                cv2.rectangle(img, (x, y), (x + w, y + h), int(r.integers(0, 255)), -1)
            return img

        def jpg(img):
            return cv2.imencode(".jpg", img)[1].tobytes()
        here = scene(1)
        turn = cv2.getPerspectiveTransform(np.float32([[0, 0], [800, 0], [800, 600], [0, 600]]), np.float32([[40, 30], [770, 0], [800, 590], [10, 560]]))
        moved = np.clip(cv2.warpPerspective(here, turn, (800, 600)).astype(int) + rnd.integers(-8, 8, (600, 800)), 0, 255).astype(np.uint8)
        a, b, c = (visual.describe(jpg(i)) for i in (here, moved, scene(2)))
        self.assertGreater(visual.compare(a, b)[0], visual.SAME)
        self.assertLess(visual.compare(a, c)[0], visual.SAME)
        self.assertIsNone(visual.describe(b"not a picture"))
        # The full path: a caption that only names the neighbourhood, recognised from a stored street photo.
        row = self.con.execute("SELECT id FROM media WHERE source_id='south'").fetchone()
        self.con.execute("INSERT OR REPLACE INTO feature VALUES(?,?,?,?)", (row["id"], len(a[0]), a[0].tobytes(), a[1].tobytes()))
        self.con.commit()
        it = sources.item("Mastodon", "pic", "link", "Bad road at Testtole in Kathmandu", "https://mastodon.example/1")
        at = locator.locate(self.con, it, None, None, jpg(moved))
        self.assertEqual((at["way_id"], at["method"], at["precision"]), (2, "picture match", "spot"))

    def test_17_upgrade(self):
        """A database made by the first version keeps its data and gains the new columns."""
        import sqlite3
        path = Path(_tmp.name) / "old.db"
        con = sqlite3.connect(path)
        con.executescript("CREATE TABLE way(id INTEGER PRIMARY KEY, class TEXT, rank INTEGER, name TEXT, name_ne TEXT, ref TEXT, surface TEXT, "
                          "oneway INTEGER, road_id INTEGER, unit_id INTEGER, length_m REAL, geom BLOB, src TEXT);"
                          "CREATE TABLE loaded(cell TEXT PRIMARY KEY, at TEXT); INSERT INTO loaded VALUES('1,1','2026-12-26T10:00:00');"
                          "CREATE TABLE media(id INTEGER PRIMARY KEY, source TEXT, source_id TEXT, kind TEXT, title TEXT, descr TEXT, url TEXT, thumb TEXT, "
                          "author TEXT, license TEXT, license_url TEXT, taken_at TEXT, item_lon REAL, item_lat REAL, lon REAL, lat REAL, place_id INTEGER, "
                          "way_id INTEGER, unit_id INTEGER, confidence REAL, method TEXT, status TEXT, why TEXT, found_at TEXT, UNIQUE(source, source_id));"
                          "INSERT INTO media(id, source, source_id, title, taken_at) VALUES(5, 'a', 'b', 'Kept', '2025-01-01');")
        con.commit()
        con.close()
        out = []

        def look():
            c = db.connect(path)
            out.extend(c.execute("SELECT title, seen_at, flag FROM media").fetchone())
            out.append(c.execute("SELECT COUNT(*) FROM loaded").fetchone()[0])
            db.close()
        t = threading.Thread(target=look)
        t.start()
        t.join()
        self.assertEqual(out, ["Kept", "2025-01-01", None, 0])

    def test_09_tiles(self):
        wx, wy = geo.to_world(X, Y)
        for z in (5, 8, 12, 15):
            self.assertTrue(mvt.build(self.con, z, int(wx * 2 ** z), int(wy * 2 ** z)))
        self.assertEqual(mvt.build(self.con, 8, 0, 0), b"")
        self.assertEqual(mvt.varint(300), b"\xac\x02")
        self.assertEqual([mvt.ints(p) for p in mvt.clip_line([(-1000, 10), (9000, 10)])], [[(mvt.LO, 10), (mvt.HI, 10)]])

    def test_18_hashtags(self):
        self.assertEqual(hashtags.find("Bad day #PrithviHighway, #खाल्डाखुल्डी। #prithvihighway", ["Nepal"]), ["PrithviHighway", "खाल्डाखुल्डी", "Nepal"])
        self.assertEqual(hashtags.spell("PrithviHighway"), "Prithvi Highway")
        POSTS[:] = [("1", "Deep potholes at Testtole, Kathmandu again #NepalRoads #FixTestMarg"),
                    ("2", "Lovely momo in Testtole #Kathmandu"),
                    ("3", "Potholes at Testtole #SomethingElse"),
                    ("4", "Landslide has blocked the road, we are stuck #NepalLandslide")]
        agent.watch_once(self.con, say=lambda m: None, eyes=None)
        got = {r["source_id"][-1]: r for r in self.con.execute("SELECT * FROM media WHERE source='Bluesky'")}
        self.assertEqual(set(got), {"1", "4"})  # 2 isn't about a road; 3 has no hashtag we follow
        self.assertIn("Testtole", got["1"]["why"])
        self.assertEqual((got["4"]["flag"], got["4"]["lon"]), ("nowhere", None))  # about a road, but where?
        self.assertIn("nowhere", [i["flag"] for i in server.api_inspect(self.con, {})["items"]])
        with self.assertRaises(server.Bad):
            server.post_media(self.con, {"status": "accepted"}, got["4"]["id"])
        server.post_media(self.con, {"status": "accepted", "way": 4, "pos": 30, "kind": "landslide", "level": 3}, got["4"]["id"])
        r = self.con.execute("SELECT * FROM report WHERE media_id=?", (got["4"]["id"],)).fetchone()
        self.assertEqual((r["kind"], r["way_id"], r["status"]), ("landslide", 4, "accepted"))

    def test_19_hashtags_learn(self):
        for _ in range(3):
            fresh = hashtags.learn(self.con, ["NepalRoads", "FixTestMarg", "travel"], True)
        self.assertEqual(fresh, [])  # added on an earlier round, or below
        state = {r["tag"]: r["state"] for r in self.con.execute("SELECT tag, state FROM hashtag")}
        self.assertEqual(state["fixtestmarg"], "on")
        self.assertNotIn("travel", state)
        for _ in range(hashtags.PAUSE_AFTER):
            hashtags.learn(self.con, ["NepalFloods"], False)
        self.assertEqual(self.con.execute("SELECT state FROM hashtag WHERE tag='nepalfloods'").fetchone()[0], "paused")
        server.post_hashtag(self.con, {"tag": "#NepalFloods"})  # yours again, and never paused now
        hashtags.learn(self.con, ["NepalFloods"], False)
        self.assertEqual(self.con.execute("SELECT state FROM hashtag WHERE tag='nepalfloods'").fetchone()[0], "on")

    def test_20_storage(self):
        place = Path(_tmp.name) / "My Drive"
        place.mkdir()
        self.assertIsNone(storage.folder())
        root = storage.connect(place, 10)
        self.assertEqual(storage.folder(), root)
        self.assertEqual(storage.connect(root), root)  # choosing the folder itself doesn't nest another one
        self.assertIsNone(storage.inside("../../test.db"))
        self.assertEqual(storage.safe("a/b:c..", "x"), "a b c")
        net.save, real = lambda url, where, stem, most: ((where / (stem + ".jpg")), (where / (stem + ".jpg")).write_bytes(b"0123456789")), net.save
        try:
            n, why = storage.sync(self.con, say=lambda m: None)
        finally:
            net.save = real
        self.assertGreater(n, 0)
        kept = {r["source"] for r in self.con.execute("SELECT source FROM media WHERE file IS NOT NULL")}
        self.assertLessEqual(kept, set(storage.COPY))  # posts and YouTube videos stay links
        m = self.con.execute("SELECT * FROM media WHERE file IS NOT NULL").fetchone()
        self.assertEqual(storage.inside(m["file"]).read_bytes(), b"0123456789")
        self.assertTrue(server.media_brief(m)["thumb"].startswith("/api/file/"))
        self.assertIsNotNone(storage.backup(self.con))
        self.assertIsNone(storage.backup(self.con))  # once a week is enough
        sources.set_config(storage_limit_gb=1e-9)
        self.assertIn("limit", storage.sync(self.con)[1] or "limit")
        sources.set_config(storage_limit_gb=10)
        place.rename(place.with_name("unplugged"))
        self.assertIsNone(storage.folder())  # and nothing is written to the empty place
        self.assertFalse(place.exists())
        place.with_name("unplugged").rename(place)

    def test_21_inbox(self):
        if not inbox.ready():
            self.skipTest("Pillow or OpenCV isn't installed")
        from PIL import Image
        import cv2
        import numpy as np
        box = storage.folder() / "Inbox"
        im = Image.new("RGB", (2000, 1500), (90, 120, 150))
        exif, lat = im.getexif(), Y + 0.0015
        d = lambda v: (int(v), int(v % 1 * 60), v * 60 % 1 * 60)  # noqa: E731
        exif.get_ifd(0x8825).update({1: "N", 2: d(lat), 3: "E", 4: d(X), 17: 90.0})
        exif.get_ifd(0x8769)[36867] = "2026:12:20 09:15:00"
        im.save(box / "IMG_1.jpg", exif=exif)
        im.save(box / "IMG_2.jpg")
        clip = cv2.VideoWriter(str(box / "drive.avi"), cv2.VideoWriter_fourcc(*"MJPG"), 5, (320, 240))
        for i in range(100):  # 20 seconds
            clip.write(np.full((240, 320, 3), i * 2, np.uint8))
        clip.release()
        (box / "drive.gpx").write_text("<gpx><trk><trkseg>" + "".join(
            f'<trkpt lat="{Y + 0.0001 * k}" lon="{X}"><time>2026-12-21T03:00:{k:02d}Z</time></trkpt>' for k in range(21)) + "</trkseg></trk></gpx>")
        (box / "broken.jpg").write_bytes(b"nope")
        rep = agent.read_inbox(self.con, say=lambda m: None, eyes=None)
        self.assertEqual(rep["imported"], 3)
        self.assertIn("broken.jpg", rep["note"])
        rows = {r["title"]: r for r in self.con.execute("SELECT * FROM media WHERE source='My files'")}
        self.assertEqual((rows["IMG_1"]["way_id"], rows["IMG_1"]["side"], rows["IMG_1"]["seen_at"]), (2, "right", "2026-12-20T09:15:00"))
        self.assertEqual(rows["IMG_2"]["flag"], "nowhere")
        frames = [r for r in rows.values() if r["clip"]]
        self.assertGreater(len(frames), 5)
        self.assertTrue(all(r["way_id"] == 2 and round(r["heading"]) == 0 for r in frames))
        self.assertEqual(sorted(f.name for f in box.iterdir()), ["broken.jpg"])  # the rest moved to its street
        self.assertTrue(storage.inside(rows["drive"]["file"]))
        self.assertIn("/api/file/", server.media_brief(frames[0])["clip"])
        self.assertEqual(agent.read_inbox(self.con, say=lambda m: None, eyes=None)["imported"], 0)

    def test_21b_replaced(self):
        """Older files move to one folder when a newer picture takes their place, and only a person deletes them."""
        if not inbox.ready():
            self.skipTest("Pillow or OpenCV isn't installed")
        from PIL import Image
        root = storage.folder()
        d = lambda v: (int(v), int(v % 1 * 60), v * 60 % 1 * 60)  # noqa: E731

        def drop(name, north, heading, day):
            im = Image.new("RGB", (800, 600), (90, 120, 150))
            exif = im.getexif()
            gps = {1: "N", 2: d(Y + north), 3: "E", 4: d(X + 2 * D)}
            exif.get_ifd(0x8825).update({**gps, 17: float(heading)})
            exif.get_ifd(0x8769)[36867] = day.replace("-", ":") + " 09:00:00"
            im.save(root / "Inbox" / name, exif=exif)

        def row(title):
            return self.con.execute("SELECT * FROM media WHERE title=? AND source='My files'", (title,)).fetchone()
        # On way 4: the same view a year apart, another direction, and a picture that proves an open problem.
        drop("north old.jpg", 0.0020, 2, "2025-03-01")
        drop("east old.jpg", 0.0020, 90, "2025-03-01")
        drop("proof old.jpg", 0.0030, 2, "2025-03-01")
        agent.read_inbox(self.con, say=lambda m: None, eyes=None)
        proof = row("proof old")
        self.con.execute("INSERT INTO report(key, media_id, kind, level, state, way_id, status) VALUES('proof', ?, 'potholes', 2, 'open', ?, 'accepted')",
                         (proof["id"], proof["way_id"]))
        self.con.commit()
        already = storage.state(self.con)["replaced"]  # from earlier tests
        size = storage.used(self.con)
        drop("north new.jpg", 0.0020, 4, "2026-12-01")
        drop("proof new.jpg", 0.0030, 4, "2026-12-01")
        agent.read_inbox(self.con, say=lambda m: None, eyes=None)
        old, new = row("north old"), row("north new")
        self.assertEqual(old["replaced_by"], new["id"])
        self.assertTrue(old["file"].startswith("Replaced/2025-03-01 ") and old["preview"].startswith("Replaced/"))
        self.assertIn("north old", old["file"])
        self.assertTrue(storage.inside(old["file"]))
        for title in ("east old", "proof old", "north new"):  # nothing newer that way, still needed, and current
            self.assertTrue(row(title)["file"].startswith("Photos/"), title)
        view = street.view(self.con, old["way_id"], old["pos_m"], 1, server.media_brief)["looks"]
        self.assertIn("north old", [m["title"] for k in view.values() for m in k])  # still there to look back at
        self.assertEqual(storage.state(self.con)["replaced"], already + 2)
        # You delete both copies: it stops showing and stops counting. Put them back and it returns.
        bigger = storage.used(self.con)
        self.assertGreater(bigger, size)
        kept = {c: storage.inside(old[c]).read_bytes() for c in ("file", "preview")}
        for c in kept:
            storage.inside(old[c]).unlink()
        storage.tidy(self.con, say=lambda m: None)
        self.assertEqual((row("north old")["status"], row("north old")["gone"]), ("removed", 1))
        self.assertEqual(storage.used(self.con), bigger - old["bytes"])
        for c, data in kept.items():
            (root / old[c]).write_bytes(data)
        storage.tidy(self.con, say=lambda m: None)
        self.assertEqual((row("north old")["status"], row("north old")["gone"]), ("auto", 0))
        # The newer picture turns out to be wrong, so the older one goes back to its street.
        server.post_media(self.con, {"status": "rejected"}, new["id"])
        storage.tidy(self.con, say=lambda m: None)
        self.assertIsNone(row("north old")["replaced_by"])
        self.assertTrue(row("north old")["file"].startswith("Photos/"))
        # Old backups are moved as well, not deleted.
        for i in range(4):
            f = root / "Backups" / f"nepal_2025-01-0{i + 1}.db.gz"
            f.write_bytes(b"x")
            os.utime(f, (1, 1))
        (root / "Backups" / f"nepal_{sources.nepal_now()[:10]}.db.gz").unlink(missing_ok=True)
        self.assertIsNotNone(storage.backup(self.con))
        self.assertEqual(len(list((root / "Backups").glob("*.gz"))), 3)
        self.assertEqual(len(list((root / "Replaced").glob("nepal_*.gz"))), 2)

    def test_22_no_x(self):
        """X isn't a source, in the code or the settings."""
        import re
        for f in [*(ROOT / "nepalmap").glob("*.py"), ROOT / "config.example.json", ROOT / "run.py", *(ROOT / "web").glob("*.js")]:
            self.assertIsNone(re.search(r"api\.x\.com|twitter|x_bearer", f.read_text(encoding="utf-8")), f.name)

    def test_90_api(self):
        box = []
        t = threading.Thread(target=server.serve, kwargs=dict(port=18770, ready=box.append, watch=False), daemon=True)
        t.start()
        while not box:
            pass
        base = f"http://127.0.0.1:{box[0].server_port}"

        def call(path, body=None, headers=None, code=200):
            req = urllib.request.Request(base + path, data=json.dumps(body).encode() if body is not None else None,
                                         headers={"Content-Type": "application/json", **(headers or {})})
            try:
                with urllib.request.urlopen(req) as r:
                    self.assertEqual(r.status, code)
                    return json.loads(r.read())
            except urllib.error.HTTPError as e:
                self.assertEqual(e.code, code, e.read())
                return None

        at = call(f"/api/at?lat={Y}&lon={X + D / 2}")
        self.assertEqual((at["road"]["ref"], at["area"][0]["name"]), ("NH99", "Kathmandu"))
        reg = call(f"/api/region?bbox={X - D},{Y - D},{X + 3 * D},{Y + 3 * D}")
        self.assertEqual({f["properties"]["layer"] for f in reg["features"]}, {"road", "place", "media"})
        unit = at["area"][0]["id"]
        self.assertIn("Test Marg", [r["name"] for r in call(f"/api/area/{unit}")["roads"]])
        self.assertEqual(call(f"/api/road/{at['road']['road_id']}")["cities"][0]["name"], "Kathmandu")
        self.assertTrue(call("/api/link", {"url": "https://www.instagram.com/p/abc/", "lat": Y, "lon": X})["ok"])
        call("/api/link", {"url": "javascript:alert(1)", "lat": Y, "lon": X}, code=400)
        v = call(f"/api/street?lat={Y + 0.001}&lon={X}")
        self.assertEqual((v["name"], round(v["pos"])), ("Left Street", 111))
        self.assertEqual(round(call("/api/step?way=2&pos=111&sense=1&by=25")["pos"]), 136)
        call("/api/problem", {"way": 2, "pos": 150, "side": "right", "kind": "drain", "level": 3, "note": "Open manhole"})
        v = call("/api/street?way=2&pos=150&sense=-1")
        self.assertIn(("drain", "left"), [(p["kind"], p["side"]) for p in v["problems"]])
        self.assertIn("drain", [u["kind"] for u in call("/api/updates?days=1")])
        todo = call("/api/inspect")["items"]
        self.assertTrue(all(i["flag_text"] for i in todo))
        first = next(i for i in todo if i["what"] == "report" and i["kind"] == "construction")
        call(f"/api/report/{first['id']}", {"status": "accepted", "way": 3, "pos": 20, "side": "both"})
        self.assertNotIn(first["id"], [i["id"] for i in call("/api/inspect")["items"] if i["what"] == "report"])
        call(f"/api/report/{first['id']}", {"kind": "nonsense"}, code=400)
        self.assertTrue(call("/api/hashtags"))
        call("/api/hashtag", {"tag": "a"}, code=400)
        f = self.con.execute("SELECT id FROM media WHERE file IS NOT NULL AND source<>'My files'").fetchone()
        if f:
            with urllib.request.urlopen(urllib.request.Request(f"{base}/api/file/{f[0]}", headers={"Range": "bytes=2-5"})) as r:
                self.assertEqual((r.status, r.read(), r.headers["Content-Range"]), (206, b"2345", "bytes 2-5/10"))
        call("/api/file/999999", code=404)
        call("/api/watch", {"unit": unit})
        self.assertEqual(len(call("/api/watch")), 1)
        call("/api/stats", headers={"Origin": "https://evil.example"}, code=403)
        call("/api/at?lat=x&lon=1", code=400)
        call("/api/area/123456", code=404)
        call("/%2e%2e/run.py", code=404)
        box[0].shutdown()


if __name__ == "__main__":
    unittest.main()

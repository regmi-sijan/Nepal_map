"""The collecting agent.

explore()  searches public sources around a place or along a street
take()     handles one find: places it on a street, looks at the picture, notes problems
read_news() turns news sentences about roads into reports
settle()   keeps one current state per problem: the newest report wins, history is kept
"""
from __future__ import annotations

import json
import time

from . import ai, db, geo, hashtags, inbox, locator, matcher, net, problems, roads, sources, storage, street, visual

ENOUGH = 12  # photos and videos that make a place "covered"
STALE_DAYS = 14  # don't search the same place again sooner than this
LOOKS = 60  # pictures the AI checks in one run, so a run always ends
FRESH_DAYS = 730  # older pictures say little about today's road
AUTO = matcher.AUTO

MEDIA = ["source", "source_id", "kind", "title", "descr", "url", "thumb", "author", "license", "license_url", "taken_at",
         "item_lon", "item_lat", "lon", "lat", "place_id", "way_id", "unit_id", "confidence", "method", "status", "why",
         "found_at", "heading", "pano", "pos_m", "side", "precision", "seen_at", "flag", "options", "file_url", "hashtags", "guess"]
SOCIAL = ("Facebook", "Instagram", "Bluesky", "Mastodon", "YouTube")  # read only when a followed hashtag is on the post
REPORT = ["key", "media_id", "kind", "level", "state", "way_id", "pos_m", "side", "unit_id", "lon", "lat", "precision",
          "seen_at", "found_at", "confidence", "status", "flag", "options", "note", "source", "url"]


def changed(con):
    db.set_meta(con, "media_version", int(db.meta(con, "media_version", 0)) + 1)


def store(con, it, at):
    """Save one placed item: (id, is it new). What a person has checked is never changed."""
    status = "review" if at["confidence"] < AUTO else at.get("status", "auto")
    row = dict(it, **{k: v for k, v in at.items() if k != "heading" or v is not None})
    row.update(item_lon=it.get("lon"), item_lat=it.get("lat"), lon=at["lon"], lat=at["lat"], status=status,
               found_at=sources.nepal_now(), options=json.dumps(at.get("options") or [], ensure_ascii=False),
               confidence=round(at["confidence"], 3), hashtags=" ".join(it.get("hashtags") or []) or None)
    with db.WRITE, con:
        old = con.execute("SELECT id, status, confidence, checked FROM media WHERE source=? AND source_id=?",
                          (it["source"], it["source_id"])).fetchone()
        if old and (old["checked"] or old["status"] in ("accepted", "rejected") or old["confidence"] >= at["confidence"]):
            return old["id"], False
        if old:
            con.execute(f"UPDATE media SET {','.join(c + '=?' for c in MEDIA)} WHERE id=?", [row.get(c) for c in MEDIA] + [old["id"]])
            mid = old["id"]
        else:
            mid = con.execute(f"INSERT INTO media({','.join(MEDIA)}) VALUES({','.join('?' * len(MEDIA))})",
                              [row.get(c) for c in MEDIA]).lastrowid
        if row["lon"] is not None:
            con.execute("INSERT OR REPLACE INTO media_box VALUES(?,?,?,?,?)", (mid, row["lon"], row["lon"], row["lat"], row["lat"]))
        changed(con)
        return mid, not old


# ---- Reports: what is wrong, where, and is it still so? -----------------

def _same_place(con, a, b):
    """Are two reports about the same stretch?"""
    if not a["way_id"] or not b["way_id"]:
        return a["unit_id"] == b["unit_id"] and geo.dist_m(a["lon"], a["lat"], b["lon"], b["lat"]) < 150
    if a["way_id"] != b["way_id"]:
        rid = [con.execute("SELECT road_id FROM way WHERE id=?", (x["way_id"],)).fetchone() for x in (a, b)]
        if not rid[0] or not rid[1] or rid[0][0] is None or rid[0][0] != rid[1][0]:
            return False
    if a["precision"] == "spot" and b["precision"] == "spot":
        return geo.dist_m(a["lon"], a["lat"], b["lon"], b["lat"]) < 80
    return a["unit_id"] == b["unit_id"]


def _alike(a, b):
    group = {"landslide": 1, "blocked": 1, "debris": 1, "flooding": 1, "potholes": 2, "broken": 2}
    return a == b or (group.get(a) is not None and group.get(a) == group.get(b))


def settle(con, r):
    """Add a report and update the others on that stretch. Returns its id, or None when it says nothing new."""
    r = dict({"media_id": None, "options": "[]", "flag": None, "note": None, "side": None, "pos_m": None}, **r)
    r["found_at"] = sources.nepal_now()
    r["seen_at"] = r.get("seen_at") or r["found_at"]
    with db.WRITE, con:
        if con.execute("SELECT 1 FROM report WHERE key=?", (r["key"],)).fetchone():
            return None
        x0, y0, x1, y1 = geo.around(r["lon"], r["lat"], 30_000)
        near = [n for n in con.execute(
            "SELECT r.* FROM report_box b JOIN report r ON r.id=b.id WHERE b.x1>=? AND b.x0<=? AND b.y1>=? AND b.y0<=? "
            "AND r.status IN ('auto','accepted') AND r.state<>'replaced'", (x0, x1, y0, y1)) if _alike(n["kind"], r["kind"]) and _same_place(con, n, r)]
        sure = r["status"] in ("auto", "accepted")
        opened = [n for n in near if n["state"] == "open"]
        if r["state"] == "fixed":
            opened = [n for n in opened if n["seen_at"] <= r["seen_at"]]
            if not opened:
                return None  # nothing we know of was broken there
            if sure:
                con.executemany("UPDATE report SET state='fixed' WHERE id=?", [(n["id"],) for n in opened])
        else:
            newer = [n for n in near if n["seen_at"] > r["seen_at"]]
            if any(n["state"] == "fixed" and n["seen_at"][:10] <= r["seen_at"][:10] for n in newer):
                r.update(status="review", flag=r["flag"] or "conflict")  # broken and fixed on the same day
            elif newer:
                r["state"] = "replaced"  # old news about something we have newer news on
            elif sure:
                con.executemany("UPDATE report SET state='replaced' WHERE id=?", [(n["id"],) for n in opened if not n["flag"] or r["precision"] == "spot"])
        rid = con.execute(f"INSERT INTO report({','.join(REPORT)}) VALUES({','.join('?' * len(REPORT))})",
                          [r.get(c) for c in REPORT]).lastrowid
        con.execute("INSERT INTO report_box VALUES(?,?,?,?,?)", (rid, r["lon"], r["lon"], r["lat"], r["lat"]))
        changed(con)
        return rid


class Agent:
    def __init__(self, con, say=print, eyes="auto"):
        self.con, self.say = con, say
        self.eyes = ai.open_eyes() if eyes == "auto" else eyes
        self.looks_left = LOOKS
        self.reset()

    def reset(self):
        self.seen, self.problems = set(), []
        self.pictures = self.unsure = self.dropped = self.added = self.reports = 0

    def call(self, what, fn, *args):
        """Run one source; a source that fails must not stop the others."""
        try:
            return fn(*args)
        except net.NetError as e:
            self.problems.append(str(e))
            self.say(f"  {what}: {e}")
            return []

    # ---- One picture, video or post -------------------------------------

    def _pictures(self, it):
        if it.get("local"):  # your own files are on disk already
            return [("image/jpeg", p.read_bytes()) for p in it["local"]]
        urls = it.get("frames") or [it.get("picture") or it.get("thumb")]
        out = []
        for u in filter(None, urls):
            try:
                out.append(net.get_bytes(u))
            except net.NetError:
                pass
        return out

    def take(self, it, hint=None, keep=False, sure=False):
        """Place one find on a street, look at it, and note what's wrong with the road. Returns its id when it was stored.

        keep: store it even when nothing says where it is, and ask a person.
        sure: a hashtag already says this is about roads in Nepal."""
        key = (it["source"], it["source_id"])
        if not it["url"] or key in self.seen:
            return None
        self.seen.add(key)
        if self.con.execute("SELECT 1 FROM media WHERE source=? AND source_id=? AND (checked IS NOT NULL OR status='rejected')", key).fetchone():
            return None
        if it.get("hashtags"):
            it = dict(it, tags=" . ".join(filter(None, [it.get("tags"), *map(hashtags.spell, it["hashtags"])])))
        at = locator.locate(self.con, it, hint, self.eyes)
        gps = it.get("lon") is not None
        if at is None and gps:
            self.dropped += 1  # outside Nepal
            return None
        finding = None
        if it["source"] in SOCIAL:
            words = problems.sentences(". ".join(filter(None, [it["title"] if it["source"] == "YouTube" else None, it.get("descr") or it["title"], it.get("tags")])))
            finding = next(filter(None, (problems.read(s, sure) for s in words)), None)
        age = street.age_days(it.get("seen_at"))
        known = self.con.execute("SELECT 1 FROM media WHERE source=? AND source_id=?", key).fetchone()
        has_picture = it.get("frames") or it.get("picture") or it.get("local")
        worth = it["kind"] != "article" and not known and self.looks_left > 0 and (age is None or age < FRESH_DAYS) \
            and (not gps or at["way_id"]) and ((self.eyes and self.eyes.can_see) or (not gps and visual.ready())) \
            and (at is not None or (has_picture and (keep or sure or finding)))
        look = None
        if worth:
            pics = self._pictures(it)
            if pics:
                self.looks_left -= 1
                look = self.eyes.look(pics, it) if self.eyes else None
                if look and look["person"] and not look["road"] and not keep:
                    self.dropped += 1  # a picture of someone, not of a street
                    return None
                if not gps:
                    if look and (look["signs"] or look["clues"]):
                        it = dict(it, tags=" . ".join(filter(None, [it.get("tags"), *look["signs"], look["clues"]])))
                    if at and visual.ready():
                        self.gather(at)
                    at = locator.locate(self.con, it, hint, self.eyes, pics[0][1]) or at
        bad = look and look["road"] and look["problem"] != "none"
        if it["source"] in SOCIAL and finding is None and not (look and look["road"]):
            self.dropped += 1  # not about a road
            return None
        if at is None:
            if not (keep or (sure and (finding or bad))):
                self.dropped += 1
                return None
            at = dict(locator.NOWHERE)
        if look and look["road"] and at["precision"] == "area" and not at["flag"]:
            at["flag"] = "street"  # a picture of a street, but which one?
        if bad or finding:
            f = look if bad else finding
            it = dict(it, guess=json.dumps({"kind": f["problem"] if bad else f["kind"], "level": f["level"]}))
        mid, new = store(self.con, it, at)
        self.added += new
        flagged = bool(at["flag"]) or at["confidence"] < AUTO
        if it["kind"] != "article" and not flagged:
            self.pictures += 1
        self.unsure += flagged and new
        if new and at["lon"] is not None:
            self.judge_road(it, at, mid, look, finding)
        return mid

    def gather(self, at):
        """Collect known street photos around a likely place, so a picture can be compared with them."""
        for o in ([at] + (at.get("options") or []))[:3]:
            key = f"refs:{o['lon']:.3f},{o['lat']:.3f}"
            if self.con.execute("SELECT 1 FROM visit WHERE target=? AND at>?", (key, sources.nepal_now(90))).fetchone():
                continue
            before = len(self.problems)
            found = self.thin(self.call("Panoramax", sources.panoramax_near, o["lon"], o["lat"], 400)
                              + self.call("Mapillary", sources.mapillary_near, o["lon"], o["lat"], 400))
            for it in found:
                g = locator.from_gps(self.con, it)
                if g:
                    self.added += store(self.con, it, g)[1]
            if len(self.problems) == before:
                with db.WRITE, self.con:
                    self.con.execute("INSERT OR REPLACE INTO visit VALUES(?,?,?,?)", (key, sources.nepal_now(), len(found), None))

    def judge_road(self, it, at, mid, look, finding):
        """Turn what the picture or caption shows into a report."""
        bad = look and look["problem"] != "none" and look["road"]
        base = dict(media_id=mid, way_id=at["way_id"], pos_m=at["pos_m"], unit_id=at["unit_id"], lon=at["lon"], lat=at["lat"],
                    precision=at["precision"], seen_at=it.get("seen_at") or it.get("taken_at"), source=it["source"], url=it["url"],
                    options=json.dumps(at.get("options") or [], ensure_ascii=False))
        if bad or finding:
            sure = look["sure"] if bad else 0.7
            if bad and finding and problems.KINDS.get(finding["kind"]) and _alike(look["problem"], finding["kind"]):
                sure = max(sure, 0.9)  # the picture and the words agree
            flag = "place" if at["confidence"] < AUTO else at["flag"] or ("street" if not at["way_id"] else None) or ("problem" if sure < 0.7 else None)
            side = at["side"]
            if bad and look["side"]:
                heading = at.get("heading", it.get("heading"))
                b = street.along(geo.unpack(self.con.execute("SELECT geom FROM way WHERE id=?", (at["way_id"],)).fetchone()[0]), at["pos_m"])[2] if at["way_id"] else None
                side = (street.picture_side(look["side"], heading, b) if b is not None else None) or side
            rid = settle(self.con, dict(base, key=f"{it['source']}:{it['source_id']}", side=side,
                                        kind=look["problem"] if bad else finding["kind"], level=look["level"] if bad else finding["level"],
                                        state=finding["state"] if finding and not bad else "open", confidence=round(at["confidence"] * sure, 3),
                                        status="review" if flag in ("place", "street", "problem") else "auto", flag=flag,
                                        note=look["note"] if look else (it.get("descr") or "")[:240]))
            self.reports += rid is not None
            self.unsure += bool(rid and flag)
        elif look and look["road"] and look["sure"] >= 0.6 and at["precision"] == "spot" and at["way_id"] and base["seen_at"]:
            # The road looks fine here. If something was wrong before, ask a person whether it's fixed.
            for r in self.con.execute("SELECT * FROM report WHERE way_id=? AND state='open' AND precision='spot' AND status IN ('auto','accepted') "
                                      "AND ABS(pos_m-?)<25 AND seen_at<?", (at["way_id"], at["pos_m"], base["seen_at"])).fetchall():
                rid = settle(self.con, dict(base, key=f"{it['source']}:{it['source_id']}:fixed:{r['id']}", side=r["side"], kind=r["kind"], level=r["level"],
                                            state="fixed", confidence=look["sure"], status="review", flag="fixed", note=look["note"]))
                self.unsure += rid is not None

    def thin(self, items):
        """Street photos come every few metres; keep the newest per 20 m of street and direction."""
        best, rest = {}, []
        for it in sorted(items, key=lambda i: i.get("taken_at") or "", reverse=True):
            at = street.attach(self.con, it["lon"], it["lat"], it.get("heading"))
            if at is None:
                continue
            look = "pano" if it.get("pano") else street.look_of(it["heading"], at["bearing"]) if it.get("heading") is not None else "?"
            year = (it.get("taken_at") or "")[:4]  # keep one per year too, to see how a spot changed
            if best.setdefault((at["way_id"], int(at["pos_m"] / 20), look, year), it) is it:
                rest.append(it)
        return rest

    # ---- Searching around a place or along a street ---------------------

    def explore(self, name, lon, lat, radius=1500, key=None, force=False, since=None):
        """Search around one point. Returns a short report."""
        key = key or f"point:{lon:.3f},{lat:.3f}"
        last = self.con.execute("SELECT at, found FROM visit WHERE target=?", (key,)).fetchone()
        if last and not force and last["at"] > sources.nepal_now(STALE_DAYS):
            return {"added": 0, "skipped": True, "at": last["at"], "problems": []}
        self.reset()
        hint = (lon, lat)

        def keep(items):
            for it in items:
                self.take(it, hint)

        self.say(f"{name}: looking within {radius / 1000:.1f} km")
        keep(self.thin(self.call("Panoramax", sources.panoramax_near, lon, lat, radius, since)
                       + self.call("Mapillary", sources.mapillary_near, lon, lat, radius, since)))
        tags = [r["shown"] for r in hashtags.active(self.con, "sure") if r["useful"] or r["shown"] in ("NepalRoads", "NepalTraffic", "NepalPotholes", "NepalLandslide", "NepalHighway")]
        for it in self.call("YouTube", sources.youtube_tags, tags[:12], since, (lon, lat, max(radius, 5000))):
            self.take(it, hint, sure=True)
        if not since:
            keep(self.call("Wikimedia Commons", sources.commons_near, lon, lat, radius))
            keep(self.call("Wikipedia", sources.wikipedia_near, lon, lat, max(radius, 2000)))
            keep(self.call("Wikipedia (Nepali)", sources.wikipedia_near, lon, lat, max(radius, 2000), "ne"))
            while self.pictures < ENOUGH and radius < 10_000 and not self.problems:
                radius = min(10_000, radius * 3)
                self.say(f"  only {self.pictures} so far, widening to {radius / 1000:.1f} km")
                keep(self.call("Wikimedia Commons", sources.commons_near, lon, lat, radius))
            if self.pictures < ENOUGH and not name.startswith("Point "):
                self.say(f"  only {self.pictures} so far, searching by name")
                keep(self.call("Wikimedia Commons", sources.commons_named, name))
        rep = self.summary()
        if not self.problems:  # a place that couldn't be searched properly is tried again next time
            with db.WRITE, self.con:
                self.con.execute("INSERT OR REPLACE INTO visit VALUES(?,?,?,?)", (key, sources.nepal_now(), self.added, json.dumps(rep)))
        self.say(f"  {self.added} new, {self.reports} road problems, {self.unsure} to check, {self.dropped} not used")
        return rep

    def summary(self):
        return {"added": self.added, "pictures": self.pictures, "reports": self.reports, "unsure": self.unsure, "dropped": self.dropped,
                "problems": sorted(set(self.problems)), "eyes": self.eyes.model if self.eyes and self.eyes.can_see else None}

    def explore_unit(self, unit_id, force=False, since=None):
        a = self.con.execute("SELECT * FROM area WHERE id=? AND level='unit'", (unit_id,)).fetchone()
        if a is None:
            raise KeyError(unit_id)
        return self.explore(a["name"], a["lon"], a["lat"], 3000, f"unit:{unit_id}", force, since)

    def explore_road(self, road_id, force=False, stops=6, since=None):
        """Walk along a road and search at evenly spaced stops."""
        r = self.con.execute("SELECT * FROM road WHERE id=?", (road_id,)).fetchone()
        if r is None:
            raise KeyError(road_id)
        name = r["name"] or r["ref"]
        pts = [p for w in self.con.execute("SELECT geom FROM way WHERE road_id=? ORDER BY id", (road_id,)) for p in geo.unpack(w["geom"])]
        chosen = [pts[0]]  # stops that are far apart from each other
        while len(chosen) < stops:
            p = max(pts, key=lambda q: min(geo.dist_m(*q, *c) for c in chosen))
            if min(geo.dist_m(*p, *c) for c in chosen) < 600:
                break
            chosen.append(p)
        total = {"added": 0, "reports": 0, "unsure": 0, "problems": []}
        for lon, lat in chosen:
            rep = self.explore(name, lon, lat, 500, f"road:{road_id}:{lon:.3f},{lat:.3f}", force, since)
            for k in ("added", "reports", "unsure"):
                total[k] += rep.get(k, 0)
            total["problems"] = sorted(set(total["problems"]) | set(rep["problems"]))
            if len(rep["problems"]) > 2:
                break
        return total

    def explore_all(self, limit=None):
        """City by city, biggest first. Safe to stop and start: finished places are skipped."""
        units = self.con.execute(
            "SELECT id FROM area WHERE level='unit' AND type<>'Protected area' ORDER BY "
            "CASE type WHEN 'Metropolitan city' THEN 0 WHEN 'Sub-metropolitan city' THEN 1 WHEN 'Municipality' THEN 2 ELSE 3 END, name").fetchall()
        done = failed = 0
        for u in units:
            if limit is not None and done >= limit:
                break
            self.looks_left = LOOKS
            rep = self.explore_unit(u["id"])
            if rep.get("skipped"):
                continue
            done += 1
            failed = failed + 1 if rep["problems"] else 0
            if failed >= 5:
                self.say("Five places in a row had problems, so I'm stopping. Run this again later to continue.")
                break
        return done

    # ---- News and alerts -------------------------------------------------

    def read_news(self, a, site):
        """Find road problems in one article, sentence by sentence. Returns how many reports it gave."""
        n = 0
        with db.WRITE, self.con:
            if self.con.execute("INSERT OR IGNORE INTO read_already VALUES(?,?)", (a["url"], sources.nepal_now())).rowcount == 0:
                return 0
        head = problems.read(a["title"])
        text = a["text"]
        if len(text) < 600 and (head or problems.ROAD.search(a["title"])):
            text = self.call(site, sources.article_text, a["url"]) or text
        for i, s in enumerate(problems.sentences(f"{a['title']}. {text}")):
            f = problems.read(s)
            if not f or n >= 40:
                continue
            at = locator.from_words(self.con, {"title": s, "descr": a["title"] if i else ""}, None, self.eyes, floor=0.2)
            if at is None:
                continue
            flag = at["flag"] or (None if at["way_id"] else "street")
            rid = settle(self.con, dict(
                key=f"{a['url']}#{i}", kind=f["kind"], level=f["level"], state=f["state"], way_id=at["way_id"], pos_m=at["pos_m"],
                unit_id=at["unit_id"], lon=at["lon"], lat=at["lat"], precision=at["precision"], seen_at=a["at"],
                confidence=round(at["confidence"], 3), status="review" if flag in ("place", "street") else "auto", flag=flag,
                options=json.dumps(at["options"], ensure_ascii=False), note=a["title"][:200], source=site, url=a["url"]))
            n += rid is not None
            self.unsure += bool(rid and flag)
        self.reports += n
        return n

    def read_alert(self, a):
        """A government disaster alert. Its position is only as good as the ward, so a person decides which road."""
        unit = roads.areas(self.con).unit_at(a["lon"], a["lat"])
        if unit is None:
            return
        near = {}
        for reach in (300, 1500, 5000):
            x0, y0, x1, y1 = geo.around(a["lon"], a["lat"], reach)
            for r in self.con.execute("SELECT w.* FROM way_box b JOIN way w ON w.id=b.id WHERE b.x1>=? AND b.x0<=? AND b.y1>=? AND b.y0<=? "
                                      "AND b.r0<=3 AND w.src<>'starter' AND (w.name IS NOT NULL OR w.ref IS NOT NULL) LIMIT 300", (x0, x1, y0, y1)):
                d, x, y, _ = geo.snap(a["lon"], a["lat"], geo.unpack(r["geom"]))
                name = r["name"] or r["ref"]
                if d <= reach and (name not in near or d < near[name][0]):
                    near[name] = (d, x, y)
            if near:
                break
        options = [dict(name=f"{n}, {d / 1000:.1f} km away", lon=x, lat=y, what="road") for n, (d, x, y) in sorted(near.items(), key=lambda t: t[1][0])[:5]]
        rid = settle(self.con, dict(key=f"bipad:{a['id']}", kind=a["kind"], level=2, state="open", way_id=None, unit_id=unit, lon=a["lon"], lat=a["lat"],
                                    precision="area", seen_at=a["at"], confidence=0.5, status="review", flag="alert",
                                    options=json.dumps(options, ensure_ascii=False), note=a["title"], source="Government alert (BIPAD)",
                                    url=f"https://bipadportal.gov.np/incidents/{a['id']}/response/"))
        self.reports += rid is not None
        self.unsure += rid is not None


# ---- Watching for changes ------------------------------------------------

def watch_once(con, say=print, eyes="auto"):
    """Read everything new since the last round. Every source keeps its own place, so a failed one catches up later."""
    a = Agent(con, say, eyes)
    total = {"added": 0, "reports": 0, "unsure": 0, "problems": []}

    def source(name, fn, first_days=3):
        row = con.execute("SELECT worked FROM feed WHERE name=?", (name,)).fetchone()
        since = row["worked"] if row and row["worked"] else sources.nepal_now(first_days)
        a.reset()
        started = sources.nepal_now()
        try:
            fn(since)
        except net.NetError as e:
            a.problems.append(str(e))
        except Exception as e:  # one odd answer from a website must not stop the watch
            a.problems.append(f"{name} sent something unexpected ({type(e).__name__})")
        ok = not a.problems
        found = a.added + a.reports
        with db.WRITE, con:
            con.execute("INSERT INTO feed VALUES(?,?,?,?,?) ON CONFLICT(name) DO UPDATE SET tried=excluded.tried, "
                        "worked=COALESCE(excluded.worked, worked), found=excluded.found, note=excluded.note",
                        (name, started, started if ok else None, found, "; ".join(sorted(set(a.problems))) or None))
        say(f"{name}: " + (f"{found} new, {a.unsure} to check" if ok else "; ".join(sorted(set(a.problems)))))
        for k in ("added", "reports", "unsure"):
            total[k] += getattr(a, k)
        total["problems"] += a.problems

    def alerts(since):
        for x in sources.government_alerts(since):
            a.read_alert(x)

    def feed(url, site):
        def go(since):
            for x in sources.news_feed(url):
                if not x["at"] or x["at"] >= sources.nepal_now(7):
                    a.read_news(x, site)
        return go

    def index(since):
        for x in sources.news_index(street.age_days(since) * 24 + 6):
            a.read_news(x, net.urllib.parse.urlsplit(x["url"]).netloc.split("www.")[-1])

    follow = {r["tag"]: r for r in hashtags.active(con)}

    def post(it):
        """Take a post when it carries a hashtag we follow, and learn from what came of it."""
        on = [follow[t.lower()] for t in it["hashtags"] or [] if t.lower() in follow]
        if not on or (it["source"], it["source_id"]) in a.seen:
            return
        known = con.execute("SELECT 1 FROM media WHERE source=? AND source_id=?", (it["source"], it["source_id"])).fetchone()
        mid = a.take(it, sure=any(r["tier"] == "sure" for r in on))
        if not known:
            for t in hashtags.learn(con, it["hashtags"], mid is not None):
                say(f"  Now following #{t}")

    def tagged(fetch):
        def go(since):
            for r in follow.values():
                for it in a.call(f"#{r['shown']}", fetch, r["shown"], since):
                    post(it)
                if len(a.problems) >= 5:
                    break  # the site is down or refusing: try again next round
        return go

    source("Government alerts", alerts, 7)
    for url in sources.config("news_feeds") or sources.FEEDS:
        site = net.urllib.parse.urlsplit(url).netloc.split("www.")[-1]
        source(site, feed(url, site))
    source("News index (GDELT)", index)
    source("Bluesky hashtags", tagged(sources.bluesky_tag))
    source("Mastodon hashtags", tagged(sources.mastodon_tag))
    if sources.config("instagram_token"):
        def campaign(since):
            for tag in (sources.config("instagram_hashtags") or [])[:5]:
                for it in a.call(f"#{tag}", sources.instagram_tag, tag, since):
                    post(it)
        source("Instagram hashtags", campaign, 1)
    if sources.config("facebook_token"):
        for page in sources.config("facebook_pages") or []:
            def posts(since, page=page):
                for it in sources.facebook_page(page, since):
                    post(it)
            source(f"Facebook: {page}", posts, 7)
    if sources.config("youtube_api_key"):
        def videos(since):
            sure = [r["shown"] for r in follow.values() if r["tier"] == "sure"]
            for i in range(0, min(len(sure), 48), 16):  # a few hashtags per search: only 100 searches a day are free
                for it in sources.youtube_tags(sure[i:i + 16], since):
                    post(it)
        source("YouTube hashtags", videos, 7)
    for w in con.execute("SELECT * FROM watch").fetchall():
        def place(since, w=w):
            rep = a.explore_unit(w["ref"], True, since) if w["kind"] == "unit" else a.explore_road(w["ref"], True, since=since)
            a.added, a.reports, a.unsure = rep["added"], rep["reports"], rep["unsure"]
        source(f"Watched: {w['name']}", place, FRESH_DAYS)
    with db.WRITE, con:
        con.execute("DELETE FROM read_already WHERE at<?", (sources.nepal_now(60),))
        con.execute("DELETE FROM feature WHERE media_id NOT IN (SELECT media_id FROM feature ORDER BY rowid DESC LIMIT 500)")
        db.set_meta(con, "watched_at", sources.nepal_now())
    storage.tidy(con, say)
    total["copied"], total["storage"] = storage.sync(con, say)
    storage.backup(con)
    return total


def read_inbox(con, say=print, eyes="auto"):
    """Bring in your own photos and clips."""
    a = Agent(con, say, eyes)
    a.looks_left = 400  # your own recordings are worth looking at closely
    done, note = inbox.run(a)
    storage.tidy(con, say)
    return dict(a.summary(), imported=done, note=note)


def watch_forever(con, say=print, stop=None, lock=None):
    """Repeat watch_once every few hours."""
    hours = max(0.5, float(sources.config("check_every_hours", 3)))
    while not (stop and stop.is_set()):
        last = db.meta(con, "watched_at")
        due = not last or last <= sources.nepal_now(hours / 24)
        if due and (lock is None or lock.acquire(blocking=False)):
            try:
                r = watch_once(con, say)
                say(f"Checked everything: {r['added']} pictures and posts, {r['reports']} road reports, {r['unsure']} to inspect")
            finally:
                if lock:
                    lock.release()
        elif storage.folder() and inbox.ready() and inbox.waiting(storage.folder()) and (lock is None or lock.acquire(blocking=False)):
            try:
                read_inbox(con, say)
            finally:
                if lock:
                    lock.release()
        if stop:
            stop.wait(60)
        else:
            time.sleep(60)


def replace_all(con, box=(-180, -90, 180, 90)):
    """After new roads are loaded, attach stored items to the streets now nearest to them."""
    moved, (w, s, e, n) = 0, box
    here = " AND lon BETWEEN ? AND ? AND lat BETWEEN ? AND ?"
    for m in con.execute("SELECT * FROM media WHERE method IN ('gps','added by you')" + here, (w, e, s, n)).fetchall():
        at = street.attach(con, m["lon"], m["lat"], m["heading"])
        spot = matcher.nearest_place(con, m["lon"], m["lat"])
        new = (at and at["way_id"], at and at["pos_m"], at and at["side"], "spot" if at else "area", spot[1]["id"] if spot else None)
        if new != (m["way_id"], m["pos_m"], m["side"], m["precision"], m["place_id"]):
            with db.WRITE, con:
                con.execute("UPDATE media SET way_id=?, pos_m=?, side=?, precision=?, place_id=? WHERE id=?", (*new, m["id"]))
            moved += 1
    for r in con.execute("SELECT * FROM report WHERE (precision='spot' OR way_id<0)" + here, (w, e, s, n)).fetchall():
        at = street.attach(con, r["lon"], r["lat"])
        if at and at["way_id"] != r["way_id"]:
            with db.WRITE, con:
                con.execute("UPDATE report SET way_id=?, pos_m=? WHERE id=?", (at["way_id"], at["pos_m"], r["id"]))
            moved += 1
    if moved:
        with db.WRITE, con:
            changed(con)
    return moved

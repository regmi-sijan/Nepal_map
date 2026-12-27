"""Decides which place, road and municipality an item belongs to, and how sure we are.

Items with GPS coordinates are snapped to the map. Items with only words (a title, a
caption) go through a small machine-learning ranker: it finds every place and road name
mentioned, describes each candidate with a few numbers, and scores them with logistic
regression. The starting weights are set by hand; `python3 run.py train` replaces them
with weights learned from items whose true position is known, if those do better.
"""
from __future__ import annotations

import difflib
import json
import math
import random
import re
import unicodedata
from collections import defaultdict

from . import db, geo, roads, street

MODEL = db.ROOT / "data" / "model.json"
AUTO, REVIEW = 0.75, 0.40  # at or above AUTO: shown. Between: asks you. Below: dropped.

FEATURES = ["bias", "words", "in_title", "unique", "context", "near", "importance", "far"]
HAND_SET = [-2.2, 1.2, 0.9, 1.6, 1.3, 2.0, 0.8, -2.2]

# Spellings that the general folding rules below can't connect.
ALIASES = {
    "Pokhara": ["Pokhara Lekhnath"], "Kabhrepalanchok": ["Kavre", "Kavrepalanchowk"], "Tanahu": ["Tanahun"],
    "Nawalpur": ["Nawalparasi East"], "Parasi": ["Nawalparasi West"], "Dadeldhura": ["Dandeldhura"],
    "Chitawan": ["Chitwan"], "Makawanpur": ["Makwanpur"], "Birgunj": ["Birganj"], "Nepalgunj": ["Nepalganj"],
    "Lalitpur": ["Patan"], "Khumbupasanglahmu": ["Khumbu Pasang Lhamu"],
}
# Nepali names for places whose starter data only has the English one.
# Streets and villages bring their own Nepali names from OpenStreetMap.
NEPALI = dict(p.split(":") for p in (
    "Achham:अछाम Arghakhanchi:अर्घाखाँची Baglung:बागलुङ Baitadi:बैतडी Bajhang:बझाङ Bajura:बाजुरा Banke:बाँके Bara:बारा "
    "Bardiya:बर्दिया Bhaktapur:भक्तपुर Bhojpur:भोजपुर Chitawan:चितवन Dadeldhura:डडेल्धुरा Dailekh:दैलेख Dang:दाङ "
    "Darchula:दार्चुला Dhading:धादिङ Dhankuta:धनकुटा Dhanusha:धनुषा Dolakha:दोलखा Dolpa:डोल्पा Doti:डोटी Gorkha:गोरखा "
    "Gulmi:गुल्मी Humla:हुम्ला Ilam:इलाम Jajarkot:जाजरकोट Jhapa:झापा Jumla:जुम्ला Kabhrepalanchok:काभ्रेपलाञ्चोक "
    "Kailali:कैलाली Kalikot:कालिकोट Kanchanpur:कञ्चनपुर Kapilbastu:कपिलवस्तु Kaski:कास्की Kathmandu:काठमाडौं "
    "Khotang:खोटाङ Lalitpur:ललितपुर Lamjung:लमजुङ Mahottari:महोत्तरी Makawanpur:मकवानपुर Manang:मनाङ Morang:मोरङ "
    "Mugu:मुगु Mustang:मुस्ताङ Myagdi:म्याग्दी Nawalpur:नवलपुर Nuwakot:नुवाकोट Okhaldhunga:ओखलढुङ्गा Palpa:पाल्पा "
    "Panchthar:पाँचथर Parasi:परासी Parbat:पर्वत Parsa:पर्सा Pyuthan:प्युठान Ramechhap:रामेछाप Rasuwa:रसुवा "
    "Rautahat:रौतहट Rolpa:रोल्पा Rupandehi:रुपन्देही Salyan:सल्यान Sankhuwasabha:संखुवासभा Saptari:सप्तरी "
    "Sarlahi:सर्लाही Sindhuli:सिन्धुली Sindhupalchok:सिन्धुपाल्चोक Siraha:सिराहा Solukhumbu:सोलुखुम्बु Sunsari:सुनसरी "
    "Surkhet:सुर्खेत Syangja:स्याङ्जा Tanahu:तनहुँ Taplejung:ताप्लेजुङ Terhathum:तेह्रथुम Udayapur:उदयपुर "
    "Pokhara:पोखरा Bharatpur:भरतपुर Birgunj:वीरगञ्ज Biratnagar:विराटनगर Butwal:बुटवल Dharan:धरान Dhangadhi:धनगढी "
    "Nepalgunj:नेपालगञ्ज Hetauda:हेटौंडा Janakpur:जनकपुर Itahari:इटहरी Ghorahi:घोराही Tulsipur:तुलसीपुर Kalaiya:कलैया "
    "Banepa:बनेपा Dhulikhel:धुलिखेल Panauti:पनौती Kirtipur:कीर्तिपुर Tokha:टोखा Damak:दमक Lahan:लहान Tansen:तानसेन "
    "Birendranagar:वीरेन्द्रनगर Siddharthanagar:सिद्धार्थनगर Gosaikunda:गोसाइँकुण्ड").split())
ENDINGS = ("स्थित", "देखि", "सम्म", "बाट", "लाई", "मा", "को", "का", "की", "ले")  # in, from, of ... written onto the name
SAME = {"rajmarg": "higbai", "rajmarga": "higbai", "lokmarg": "higbai", "lokmarga": "higbai", "राजमार्ग": "higbai",
        "लोकमार्ग": "higbai", "arniko": "araniko"}
# Words that are part of many names and say nothing on their own.
GENERIC = {"nepal", "temple", "mandir", "road", "marg", "chowk", "tole", "bazar", "bazaar", "park", "school", "village",
           "city", "river", "bridge", "highway", "street", "museum", "lake", "hill", "view", "point", "new", "old",
           "east", "west", "north", "south", "stupa", "gate", "garden", "market", "tower", "church", "mosque",
           "monastery", "gumba", "the", "rajmarg", "lokmarg", "corridor", "sadak", "house", "hotel", "main", "ring", "statue", "pokhari", "danda", "gaun"}


def tokens(text):
    """Words, folded so that common spelling variants of Nepali names come out the same."""
    text = "".join(c for c in unicodedata.normalize("NFD", (text or "").lower()) if not "\u0300" <= c <= "\u036f")
    return [_skeleton(t) for t in re.findall(r"[a-z0-9]+|[\u0900-\u0963\u0971-\u097f]+", unicodedata.normalize("NFC", text))]


_DEVA = str.maketrans({"ँ": "ं", "ी": "ि", "ू": "ु", "ष": "स", "श": "स", "व": "ब", "़": None, "\u200c": None, "\u200d": None})


def _skeleton(t):
    if t[0] > "z":  # Devanagari: drop endings and merge letters that are often swapped
        for end in ENDINGS:
            if t.endswith(end) and len(t) - len(end) >= 3:
                t = t[:-len(end)]
                break
        t = SAME.get(t, t)
        return t.translate(_DEVA)
    if t in SAME:
        return SAME[t]
    for a, b in (("chh", "ch"), ("ksh", "x"), ("aa", "a"), ("ee", "i"), ("oo", "u"), ("ou", "au"), ("sh", "s"),
                 ("bh", "b"), ("dh", "d"), ("th", "t"), ("ph", "p"), ("gh", "g"), ("jh", "j"), ("kh", "k"),
                 ("lh", "l"), ("v", "b"), ("w", "b"), ("z", "j"), ("y", "i")):
        t = t.replace(a, b)
    return re.sub(r"(.)\1+", r"\1", t)


GENERIC_FOLDED = {_skeleton(g) for g in GENERIC}


class Gazetteer:
    """Every name on the map, ready for lookup."""

    def __init__(self, con):
        self.con, self.areas = con, roads.areas(con)
        self.entries, self.by_name = [], defaultdict(list)
        self.joined = {}  # "prithvihighway" to its two words, for hashtags written without capitals
        weight = {"Metropolitan city": 1.0, "Sub-metropolitan city": 0.95, "Municipality": 0.8, "Rural municipality": 0.6,
                  "Protected area": 0.5, "District": 0.7}
        for r in con.execute("SELECT * FROM area WHERE level IN ('unit','district')"):
            self._add("area", r["id"], r["name"], r["name_ne"], r["lon"], r["lat"], weight[r["type"]],
                      r["id"] if r["level"] == "unit" else None, r["type"])
        for r in con.execute("SELECT * FROM place"):
            self._add("place", r["id"], r["name"], r["name_ne"], r["lon"], r["lat"], r["importance"], r["unit_id"], r["kind"])
        for r in con.execute(
                "SELECT r.id, r.name, r.name_ne, r.rank, w.unit_id, w.id AS wid, b.x0, b.x1, b.y0, b.y1, MAX(w.length_m) "
                "FROM road r JOIN way w ON w.road_id=r.id JOIN way_box b ON b.id=w.id "
                "WHERE r.name IS NOT NULL GROUP BY r.id"):
            self._add("road", r["id"], r["name"], r["name_ne"], (r["x0"] + r["x1"]) / 2, (r["y0"] + r["y1"]) / 2,
                      max(0.2, 0.7 - 0.1 * r["rank"]), r["unit_id"], "road")

    def _add(self, what, id_, name, name_ne, lon, lat, weight, unit, kind):
        e = dict(what=what, id=id_, name=name, lon=lon, lat=lat, weight=weight, unit=unit, kind=kind)
        keys = {tuple(tokens(n)) for n in [name, name_ne, *ALIASES.get(name, []), NEPALI.get(name) if what == "area" else None] if n}
        keys = {k for k in keys if k and not all(t in GENERIC_FOLDED or len(t) < 3 for t in k)}
        e["keys"] = keys
        self.entries.append(e)
        for k in keys:
            self.by_name[k].append(e)
            if len(k) > 1:
                self.joined["".join(k)] = k

    def where(self, e):
        """'Thamel, Kathmandu, Bagmati'"""
        chain = self.areas.chain(e["unit"] if e["unit"] else e["id"] if e["what"] == "area" else None)
        names = [e["name"]] + [a["name"] for a in chain]
        return ", ".join(n for i, n in enumerate(names) if n not in names[:i])

    def search(self, q, limit=12):
        want = tokens(q)
        if not want:
            return []
        hits = []
        for e in self.entries:
            best = 0
            for k in e["keys"]:
                if all(any(t == w or (i == len(want) - 1 and t.startswith(w)) for t in k) for i, w in enumerate(want)):
                    best = max(best, len(want) / len(k) + (0.5 if list(k[:len(want)])[:-1] == want[:-1] and k[0].startswith(want[0]) else 0))
            if best:
                hits.append((best + e["weight"], e))
        if not hits and len(want) == 1 and len(want[0]) > 3:  # maybe a typo
            close = set(difflib.get_close_matches(want[0], {k[0] for k in self.by_name}, 5, 0.75))
            hits = [(e["weight"], e) for e in self.entries if any(k[0] in close for k in e["keys"])]
        hits.sort(key=lambda h: -h[0])
        return [dict(what=e["what"], id=e["id"], name=e["name"], kind=e["kind"], lon=e["lon"], lat=e["lat"],
                     where=self.where(e)) for _, e in hits[:limit]]


_cache = {}


def gazetteer(con):
    """Cached until places or roads are added."""
    path = con.execute("PRAGMA database_list").fetchone()[2]
    stamp = tuple(con.execute("SELECT (SELECT COUNT(*) FROM place), (SELECT COUNT(*) FROM road)").fetchone())
    if _cache.get(path, (None,))[0] != stamp:
        _cache[path] = (stamp, Gazetteer(con))
    return _cache[path][1]


# ---- The ranker ----------------------------------------------------------

def load_weights():
    try:
        m = json.loads(MODEL.read_text())
        if m["features"] == FEATURES:
            return m["weights"]
    except (OSError, ValueError, KeyError):
        pass
    return HAND_SET


def sigmoid(v):
    return 1 / (1 + math.exp(-max(-30, min(30, v))))


def candidates(gaz, it, hint=None):
    """Every place the item's words could mean, as (entry, features)."""
    title, body = tokens(it.get("title")), tokens(" . ".join(filter(None, [it.get("descr"), it.get("tags")])))
    found = {}
    for words, is_title in ((title, True), (body, False)):
        for n in range(min(5, len(words)), 0, -1):
            for i in range(len(words) - n + 1):
                key = tuple(words[i:i + n])
                for e in gaz.by_name.get(key, ()):
                    old = found.get((e["what"], e["id"]))
                    if old is None or (n, is_title) > (old[1], old[2]):
                        found[e["what"], e["id"]] = (e, n, is_title, key)
        for w in words:
            for e in gaz.by_name.get(gaz.joined.get(w), ()):
                found.setdefault((e["what"], e["id"]), (e, len(gaz.joined[w]), is_title, gaz.joined[w]))
    mentioned = set(title) | set(body)
    out = []
    for e, n, is_title, key in found.values():
        spots = []
        for o in gaz.by_name[key]:  # how many different places share this name?
            if all(geo.dist_m(o["lon"], o["lat"], *s) > 20_000 for s in spots):
                spots.append((o["lon"], o["lat"]))
        chain = gaz.areas.chain(e["unit"])
        context = any(set(tokens(a["name"])) <= mentioned for a in chain
                      if a["id"] != e["id"] and a["name"] != e["name"])
        d = geo.dist_m(*hint, e["lon"], e["lat"]) if hint else None
        out.append((e, [1.0, min(n, 3) / 3, float(is_title), 1 / len(spots), float(context),
                        math.exp(-d / 10_000) if hint else 0.0, e["weight"], float(bool(hint) and d > 60_000)]))
    return out


def rank(gaz, it, hint=None, weights=None):
    """Candidates with a confidence, best first."""
    weights = weights or load_weights()
    scored = sorted(((sigmoid(sum(a * b for a, b in zip(weights, f))), e) for e, f in candidates(gaz, it, hint)),
                    key=lambda s: -s[0])
    if len(scored) > 1:
        # Two strong answers far apart means we don't really know.
        p, best = scored[0]
        rival = next((q for q, e in scored[1:] if geo.dist_m(best["lon"], best["lat"], e["lon"], e["lat"]) > 25_000), 0)
        scored[0] = (p * (1 - 0.5 * rival / p), best)
    return scored


# ---- Placing an item -----------------------------------------------------

def nearest_way(con, lon, lat, reach=60, max_rank=7, exact_only=True, finished=False, heading=None):
    """(distance, lon, lat, way) of the closest road, or None. At a junction, a heading picks the street it runs along."""
    x0, y0, x1, y1 = geo.around(lon, lat, reach)
    best = None
    for r in con.execute(
            "SELECT w.* FROM way_box b JOIN way w ON w.id=b.id "
            "WHERE b.x1>=? AND b.x0<=? AND b.y1>=? AND b.y0<=? AND b.r0<=?", (x0, x1, y0, y1, max_rank)):
        if exact_only and r["src"] == "starter":
            continue  # starter highways can be a kilometre off
        if finished and r["state"] == "construction":
            continue
        pts = geo.unpack(r["geom"])
        d, x, y, i = geo.snap(lon, lat, pts)
        score = d + (12 if r["rank"] == 7 else 0)  # a street beats the footpath beside it
        if heading is not None:
            off = abs((heading - street.bearing(pts[i], pts[i + 1]) + 90) % 180 - 90)
            score += off / 90 * 8  # most street photos look along their street
        if d <= reach and (best is None or score < best[0]):
            best = (score, d, x, y, r)
    return best and best[1:]


def nearest_place(con, lon, lat, reach=300):
    x0, y0, x1, y1 = geo.around(lon, lat, reach)
    rows = con.execute("SELECT p.* FROM place_box b JOIN place p ON p.id=b.id WHERE b.x1>=? AND b.x0<=? AND b.y1>=? AND b.y0<=?",
                       (x0, x1, y0, y1)).fetchall()
    rows = [(geo.dist_m(lon, lat, r["lon"], r["lat"]), r) for r in rows]
    rows = [r for r in rows if r[0] <= reach]
    return min(rows, key=lambda r: r[0]) if rows else None


# ---- Learning ------------------------------------------------------------

def samples(con, seed=7):
    """Items whose position is known, with their words turned into candidates."""
    gaz, rnd, out = gazetteer(con), random.Random(seed), []
    for r in con.execute("SELECT * FROM media WHERE kind IN ('photo','video','article','link') AND source NOT IN ('Mapillary','Panoramax') "
                         "AND (method='gps' OR status='accepted')"):
        # Half the time pretend it was found by searching near its true position,
        # as happens in real use; the other half give no hint at all.
        hint = None
        if rnd.random() < 0.5:
            hint = (r["lon"] + rnd.gauss(0, 0.04), r["lat"] + rnd.gauss(0, 0.04))
        cs = []
        for e, f in candidates(gaz, dict(r), hint):
            ok = geo.dist_m(r["lon"], r["lat"], e["lon"], e["lat"]) < 3000 or (e["what"] == "area" and e["id"] == r["unit_id"])
            cs.append((f, int(ok)))
        if cs:
            out.append(cs)
    return out


def evaluate(weights, groups):
    """(share of items whose top answer is right, average log loss)"""
    right = loss = n = 0
    for cs in groups:
        ps = [(sigmoid(sum(a * b for a, b in zip(weights, f))), y) for f, y in cs]
        right += max(ps)[1]
        for p, y in ps:
            loss -= math.log(max(1e-9, p if y else 1 - p))
            n += 1
    return right / len(groups), loss / n


def fit(groups, start=HAND_SET, epochs=60, rate=0.3, pull=0.002):
    """Logistic regression by gradient descent, starting from and gently pulled towards `start`."""
    w, rnd = list(start), random.Random(1)
    groups = list(groups)
    for ep in range(epochs):
        rnd.shuffle(groups)
        step = rate / (1 + ep * 0.1)
        for cs in groups:
            for f, y in cs:
                err = sigmoid(sum(a * b for a, b in zip(w, f))) - y
                for i, x in enumerate(f):
                    w[i] -= step / len(cs) * err * x
            for i in range(len(w)):
                w[i] -= step * pull * (w[i] - start[i])
    return w


def train(con, need=150):
    groups = samples(con)
    if len(groups) < need:
        return {"trained": False, "items": len(groups), "need": need}
    random.Random(3).shuffle(groups)
    cut = len(groups) // 4
    test, learn = groups[:cut], groups[cut:]
    w, before = fit(learn), load_weights()
    a0, l0 = evaluate(before, test)
    a1, l1 = evaluate(w, test)
    better = l1 < l0 and a1 >= a0 - 0.01
    if better:
        MODEL.write_text(json.dumps({"features": FEATURES, "weights": [round(v, 4) for v in w], "items": len(learn)}))
    return {"trained": better, "items": len(groups), "right_before": round(a0, 3), "right_after": round(a1, 3),
            "loss_before": round(l0, 3), "loss_after": round(l1, 3)}

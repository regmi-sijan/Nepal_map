"""The hashtags the agent follows, and how it learns which ones are worth it.

"sure" hashtags already say Nepal and roads. "broad" ones, like #Kathmandu, only count
when the post also names a place and a road problem. Hashtags that keep turning up in
useful posts are added; ones that never lead anywhere are paused. Yours are never touched.
"""
from __future__ import annotations

import re

from . import db

SURE = """
NepalRoads NepalRoad RoadsOfNepal NepalHighway NepalHighways NepalTraffic NepalTrafficPolice NepalRoadSafety RoadSafetyNepal
NepalPotholes PotholesOfNepal NepalLandslide NepalLandslides NepalFlood NepalFloods NepalRoadConstruction
KathmanduRoads KathmanduTraffic KathmanduPotholes KathmanduRingRoad PokharaRoads PokharaTraffic
PrithviHighway BPHighway AranikoHighway ArnikoHighway SiddharthaHighway MahendraHighway EastWestHighwayNepal TribhuvanHighway
NarayangadhMuglin MuglinNarayangadh NarayanghatMugling NarayangadhButwal ButwalNarayangadh KarnaliHighway PasangLhamuHighway
MidHillHighway PushpalalHighway KantiLokpath KoshiHighway MechiHighway KaligandakiCorridor BeniJomsom Nagdhunga NagdhungaTunnel
KathmanduTeraiFastTrack Siddhababa
नेपालसडक खाल्डाखुल्डी खाल्डो सडकअवस्था सडकमर्मत सडकनिर्माण सडकखण्ड पहिरो सडकअवरुद्ध पृथ्वीराजमार्ग अरनिकोराजमार्ग
सिद्धार्थराजमार्ग बीपीराजमार्ग नारायणगढमुग्लिन काठमाडौंसडक
""".split()
BROAD = "Nepal Kathmandu Pokhara Chitwan Lalitpur Bhaktapur Butwal Biratnagar नेपाल काठमाडौं पोखरा सडक राजमार्ग बाटो".split()
# Too common to say anything about roads in Nepal, so never added by the agent.
DULL = {"news", "travel", "trending", "viral", "photography", "photo", "video", "asia", "world", "india", "love", "nature",
        "himalayas", "mountains", "trekking", "everest", "breaking", "breakingnews", "road", "roads", "traffic", "climate", "weather"}
ADD_AFTER, ADD_SHARE = 3, 0.5  # useful posts needed before the agent adds a hashtag, and their share
PAUSE_AFTER = 60  # posts without a single useful one before it is paused

TAG = re.compile(r"[#＃]([\w\u0900-\u0963\u0971-\u097f]+)")


def clean(tag):
    return re.sub(r"[^\w\u0900-\u0963\u0971-\u097f]", "", tag or "").strip("_")[:60]


def find(text, more=None):
    """Hashtags in a text, plus any the site lists separately. In order, without repeats."""
    out = {}
    for t in TAG.findall(text or "") + [m for m in more or [] if m]:
        out.setdefault(clean(t).lower(), clean(t))
    return [t for t in out.values() if t]


def spell(tag):
    """'PrithviHighway' to 'Prithvi Highway'."""
    return re.sub(r"(?<=[a-z])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])|_|(?<=\D)(?=\d)", " ", tag)


def seed(con):
    with db.WRITE, con:
        for tier, tags in (("sure", SURE), ("broad", BROAD)):
            con.executemany("INSERT OR IGNORE INTO hashtag(tag, shown, tier, state, origin) VALUES(?,?,?,'on','start')",
                            [(t.lower(), t, tier) for t in tags])


def active(con, tier=None):
    q = "SELECT * FROM hashtag WHERE state='on'" + (" AND tier=?" if tier else "") + " ORDER BY tier DESC, useful DESC, tag"
    return con.execute(q, (tier,) if tier else ()).fetchall()


def add(con, tag, origin="you", tier="sure"):
    tag = clean(tag)
    if len(tag) < 3:
        return None
    with db.WRITE, con:
        con.execute("INSERT INTO hashtag(tag, shown, tier, state, origin) VALUES(?,?,?,'on',?) "
                    "ON CONFLICT(tag) DO UPDATE SET state='on', origin=excluded.origin", (tag.lower(), tag, tier, origin))
    return tag


def learn(con, tags, useful):
    """Remember whether a post with these hashtags led to anything. Returns hashtags newly added."""
    fresh = []
    with db.WRITE, con:
        for t in tags:
            low = t.lower()
            if low in DULL or len(low) < 4:
                continue
            con.execute("INSERT INTO hashtag(tag, shown, tier, state, origin) VALUES(?,?,'broad','noticed','agent') ON CONFLICT(tag) DO NOTHING", (low, t))
            con.execute("UPDATE hashtag SET seen=seen+1, useful=useful+? WHERE tag=?", (int(useful), low))
            r = con.execute("SELECT * FROM hashtag WHERE tag=?", (low,)).fetchone()
            if r["state"] == "noticed" and r["useful"] >= ADD_AFTER and r["useful"] >= ADD_SHARE * r["seen"]:
                con.execute("UPDATE hashtag SET state='on' WHERE tag=?", (low,))
                fresh.append(t)
            elif r["state"] == "on" and r["origin"] != "you" and r["seen"] >= PAUSE_AFTER and not r["useful"]:
                con.execute("UPDATE hashtag SET state='paused' WHERE tag=?", (low,))
    return fresh

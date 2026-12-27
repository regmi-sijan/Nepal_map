"""Works out which street a picture, post or news sentence belongs to.

Uses, in order of trust: GPS, a match with known street photos, and names. A road name
plus a place name pins the right part of the right road. Whatever stays uncertain is
returned with a `flag` that says why, so a person can decide.
"""
from __future__ import annotations

from . import geo, matcher, roads, street, visual

AUTO, REVIEW = matcher.AUTO, matcher.REVIEW

FLAGS = {
    "place": "Not sure which place this is",
    "street": "The area is known, but not the street",
    "spot": "The road is right, but not the exact spot",
    "problem": "Not sure what is wrong with the road",
    "fixed": "A newer picture looks fine. Is it fixed?",
    "conflict": "Sources disagree about this road",
    "nowhere": "No GPS and no place name. Where is this?",
    "alert": "Government alert nearby. Is this road affected?",
}


NOWHERE = dict(lon=None, lat=None, unit_id=None, way_id=None, pos_m=None, side=None, place_id=None, precision=None, confidence=0.0,
               method="unknown", status="review", flag="nowhere", options=[], why="Nothing in it says where it is")


def _options(gaz, ranked, limit=6):
    return [dict(name=gaz.where(e), lon=e["lon"], lat=e["lat"], what=e["what"]) for _, e in ranked[:limit]]


def from_gps(con, it):
    unit = roads.areas(con).unit_at(it["lon"], it["lat"])
    if unit is None:
        return None
    at, spot = street.attach(con, it["lon"], it["lat"], it.get("heading")), matcher.nearest_place(con, it["lon"], it["lat"])
    out = dict(lon=it["lon"], lat=it["lat"], unit_id=unit, way_id=None, pos_m=None, side=None, precision="area",
               place_id=spot[1]["id"] if spot else None, confidence=0.95, method="gps", flag=None, options=[],
               why="GPS position from the source")
    if at:
        w = con.execute("SELECT name, ref FROM way WHERE id=?", (at["way_id"],)).fetchone()
        out.update(way_id=at["way_id"], pos_m=at["pos_m"], side=at["side"], precision="spot",
                   why=f"GPS position from the source, {at['dist']:.0f} m from {w['name'] or w['ref'] or 'an unnamed road'}")
    return out


def _middle(con, ways, near=None):
    """A sensible point on some road pieces: next to a place, or halfway along."""
    if near:
        best = None
        for w in ways:
            d, x, y, _ = geo.snap(*near, geo.unpack(w["geom"]))
            if best is None or d < best[0]:
                best = (d, w)
        w = best[1]
        _, pos, _, _ = street.project(geo.unpack(w["geom"]), *near)
        return w, pos, best[0]
    half, w = sum(w["length_m"] for w in ways) / 2, None
    for w in ways:
        if half <= w["length_m"]:
            break
        half -= w["length_m"]
    return w, min(half, w["length_m"]), None


def from_words(con, it, hint=None, eyes=None, floor=REVIEW):
    """Place something by the names in its text. Below `floor` the guess isn't worth anyone's time."""
    gaz = matcher.gazetteer(con)
    ranked = matcher.rank(gaz, it, hint)
    if not ranked:
        return None
    places = [(p, e) for p, e in ranked if e["what"] != "road"]
    named = [(p, e) for p, e in ranked if e["what"] == "road"]
    out = dict(way_id=None, pos_m=None, side=None, place_id=None, options=_options(gaz, ranked), flag=None, method="text")

    if named:
        road_ids = {e["id"] for _, e in named}
        for p, e in places[:4]:
            district = e["what"] == "area" and e["unit"] is None
            units = [r[0] for r in con.execute("SELECT id FROM area WHERE parent=?", (e["id"],))] if district else [e["unit"]]
            q = ",".join("?" * len(road_ids)), ",".join("?" * len(units))
            ways = con.execute(f"SELECT * FROM way WHERE road_id IN ({q[0]}) AND unit_id IN ({q[1]}) ORDER BY id",
                               (*road_ids, *units)).fetchall()
            if not ways:
                continue
            spot = (e["lon"], e["lat"]) if e["what"] == "place" else None
            w, pos, away = _middle(con, ways, spot)
            lon, lat, _ = street.along(geo.unpack(w["geom"]), pos)
            # Two names that agree with each other are far stronger than either alone.
            conf = min(0.96, 1 - (1 - p) * (1 - max(q for q, _ in named)) * 0.5)
            close = spot is not None and away < 300
            out.update(lon=lon, lat=lat, unit_id=w["unit_id"], way_id=w["id"], pos_m=round(pos, 1),
                       precision="spot" if close else "stretch", confidence=conf, flag=None if close else "spot",
                       place_id=e["id"] if e["what"] == "place" else None,
                       why=f"Mentions {w['name'] or w['ref']} and {gaz.where(e)}")
            return out
    conf, e = ranked[0]
    why = f"Mentions {gaz.where(e)}"
    if eyes and REVIEW * 0.6 <= conf < AUTO:
        verdict = eyes.choose(it, [(gaz.where(c), p) for p, c in ranked[:6]])
        if verdict:
            choice, sure = verdict
            out["method"] = "text + AI"
            if choice == 0:
                conf *= 0.4
            else:
                conf, e = (max(conf, 0.5 + 0.4 * sure) if choice == 1 else 0.5 + 0.35 * sure), ranked[choice - 1][1]
                why = f"Mentions {gaz.where(e)}, and the AI agrees"
    if conf < floor:
        return None
    if e["what"] == "road":
        ways = con.execute("SELECT * FROM way WHERE road_id=? ORDER BY id", (e["id"],)).fetchall()
        w, pos, _ = _middle(con, ways)
        lon, lat, _ = street.along(geo.unpack(w["geom"]), pos)
        long = sum(x["length_m"] for x in ways) > 3000
        out.update(lon=lon, lat=lat, unit_id=w["unit_id"], way_id=w["id"], pos_m=round(pos, 1), precision="stretch",
                   confidence=conf * (0.8 if long else 1), flag="spot", why=why)
    else:
        unit = e["unit"] or roads.areas(con).unit_at(e["lon"], e["lat"])
        out.update(lon=e["lon"], lat=e["lat"], unit_id=unit, precision="area", confidence=conf, why=why,
                   place_id=e["id"] if e["what"] == "place" else None)
    if out["confidence"] < AUTO:
        out["flag"] = "place"
    return out


def locate(con, it, hint=None, eyes=None, picture=None):
    """The best answer from everything we have, or None when nothing points to Nepal."""
    if it.get("lon") is not None and it.get("lat") is not None:
        return from_gps(con, it)
    at = from_words(con, it, hint, eyes)
    if picture is not None and visual.ready():
        spots = [(o["lon"], o["lat"]) for o in at["options"][:4]] if at else []
        if hint:
            spots.append(tuple(hint))
        seen = visual.recognise(con, picture, spots) if spots else None
        if seen:
            n, r = seen
            at = dict(at or {}, lon=r["lon"], lat=r["lat"], unit_id=r["unit_id"], way_id=r["way_id"], pos_m=r["pos_m"],
                      side=r["side"], place_id=r["place_id"], precision="spot", confidence=0.93, method="picture match",
                      heading=r["heading"], flag=None, options=(at or {}).get("options", []),
                      why=f"Shows the same place as a street photo from {r['taken_at'] or 'an unknown date'} ({n} matching points)")
    return at

"""Sides, directions and moving along a street.

Every stored street has a drawn direction. Positions are metres from its start, and
"left" and "right" are as seen when travelling that way. Street view turns this into
what the person sees: up the street, down the street, left side, right side.
"""
from __future__ import annotations

import math
import time

from . import geo, matcher

COMPASS = ["north", "northeast", "east", "southeast", "south", "southwest", "west", "northwest"]
SHOWN = "status IN ('auto','accepted')"
FLIP = {"left": "right", "right": "left"}
NEAR = 45  # metres: pictures this close are shown
HERE = 20  # metres: among these, the newest is shown first


def bearing(a, b):
    """Degrees clockwise from north."""
    k = math.cos(math.radians((a[1] + b[1]) / 2))
    return math.degrees(math.atan2((b[0] - a[0]) * k, b[1] - a[1])) % 360


def compass(deg):
    return COMPASS[round(deg / 45) % 8]


def angle(a, b):
    """Turn from a to b, -180 to 180. Positive is to the right."""
    return (b - a + 180) % 360 - 180


def along(pts, pos):
    """(lon, lat, bearing) at a distance from the start of a line."""
    left = max(0.0, pos)
    for a, b in zip(pts, pts[1:]):
        d = geo.dist_m(*a, *b)
        if left <= d and d > 0:
            t = left / d
            return a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1]), bearing(a, b)
        left -= d
    a, b = pts[-2], pts[-1]
    return b[0], b[1], bearing(a, b)


def cut(pts, start, end):
    """The part of a line between two positions."""
    total = geo.length_m(pts)
    start, end = max(0.0, start), min(total, end)
    if end - start < 0.5:
        return []
    out, at = [along(pts, start)[:2]], 0.0
    for a, b in zip(pts, pts[1:]):
        at += geo.dist_m(*a, *b)
        if start < at < end:
            out.append(b)
    return out + [along(pts, end)[:2]]


def project(pts, lon, lat):
    """Where a point falls on a line: (distance, position, side or None, bearing)."""
    d, x, y, i = geo.snap(lon, lat, pts)
    pos = geo.length_m(pts[:i + 1]) + geo.dist_m(*pts[i], x, y)
    (x1, y1), (x2, y2) = pts[i], pts[i + 1]
    cross = (x2 - x1) * (lat - y1) - (y2 - y1) * (lon - x1)
    side = None if d < 3 else "left" if cross > 0 else "right"  # GPS can't tell below 3 m
    return d, pos, side, bearing(pts[i], pts[i + 1])


def look_of(heading, facing):
    """Which way a camera points for someone facing along the street."""
    t = angle(facing, heading)
    return "up" if abs(t) <= 45 else "down" if abs(t) >= 135 else "right" if t > 0 else "left"


def attach(con, lon, lat, heading=None, reach=40):
    """The street, position and side for a picture taken at a point."""
    near = matcher.nearest_way(con, lon, lat, reach, heading=heading)
    if near is None:
        return None
    way = near[3]
    d, pos, side, b = project(geo.unpack(way["geom"]), lon, lat)
    if heading is not None:
        look = look_of(heading, b)
        if look in ("left", "right"):
            side = look  # a sideways picture shows the side it points at, wherever the camera stood
    return dict(way_id=way["id"], pos_m=round(pos, 1), side=side, dist=d, bearing=b)


def picture_side(in_picture, heading, b):
    """'left' or 'right' in a picture to the side of the street."""
    if in_picture not in FLIP or heading is None:
        return in_picture if in_picture == "both" else None
    look = look_of(heading, b)
    return in_picture if look == "up" else FLIP[in_picture] if look == "down" else look


# ---- Moving --------------------------------------------------------------

def _way(con, way_id):
    r = con.execute("SELECT * FROM way WHERE id=?", (way_id,)).fetchone()
    return (r, geo.unpack(r["geom"])) if r else (None, None)


def _exits(con, node, came_from=None):
    """Streets leaving a junction: (way row, start position, sense, bearing)."""
    out = []
    for e in con.execute("SELECT * FROM edge WHERE u=? OR v=?", (node, node)):
        w, pts = _way(con, e["way_id"])
        if w is None:
            continue
        for at, sense, nxt in ((e["i0"], 1, e["i0"] + 1), (e["i1"], -1, e["i1"] - 1)):
            if (sense == 1 and e["u"] != node) or (sense == -1 and e["v"] != node) or (e["id"], sense) == came_from:
                continue
            out.append((w, geo.length_m(pts[:at + 1]), sense, bearing(pts[at], pts[nxt])))
    return out


def _end_node(con, way_id, sense):
    e = con.execute(f"SELECT * FROM edge WHERE way_id=? ORDER BY i0 {'DESC' if sense > 0 else 'ASC'} LIMIT 1", (way_id,)).fetchone()
    return (e["v"], (e["id"], -1)) if sense > 0 else (e["u"], (e["id"], 1))


def advance(con, way_id, pos, sense, by):
    """Move along the street, continuing onto the next piece where this one ends."""
    if by < 0:
        w, p, s, end = advance(con, way_id, pos, -sense, -by)
        return w, p, -s, end
    for _ in range(50):
        w, pts = _way(con, way_id)
        total = geo.length_m(pts)
        new = pos + sense * by
        if 0 <= new <= total:
            return way_id, new, sense, False
        by = new - total if sense > 0 else -new
        node, came = _end_node(con, way_id, sense)
        facing = along(pts, total if sense > 0 else 0)[2] + (0 if sense > 0 else 180)
        ways_on = [(w["road_id"] is None or x[0]["road_id"] != w["road_id"], abs(angle(facing, x[3])), x)
                   for x in _exits(con, node, came)]
        ways_on = [x for x in ways_on if x[1] < (120 if not x[0] else 60)]
        if not ways_on:
            return way_id, total if sense > 0 else 0.0, sense, True
        nxt = min(ways_on, key=lambda x: x[:2])[2]
        way_id, pos, sense = nxt[0]["id"], nxt[1], nxt[2]
    return way_id, pos, sense, True


def turns(con, way_id, pos, facing):
    """Other streets at the junction you're standing at."""
    w, pts = _way(con, way_id)
    best = None
    for e in con.execute("SELECT * FROM edge WHERE way_id=?", (way_id,)):
        for i, n in ((e["i0"], e["u"]), (e["i1"], e["v"])):
            d = abs(geo.length_m(pts[:i + 1]) - pos)
            if d < 20 and (best is None or d < best[0]):
                best = (d, n)
    out = []
    for x, start, sense, b in _exits(con, best[1]) if best else ():
        t = angle(facing, b)
        if x["id"] == way_id or abs(t) < 25 or abs(t) > 155:
            continue
        out.append(dict(way=x["id"], pos=round(start + sense * 12, 1), sense=sense, name=x["name"] or x["ref"],
                        **{"class": x["class"]}, turn="right" if t > 0 else "left"))
    return out


# ---- What you see --------------------------------------------------------

def age_days(date):
    try:
        return max(0, (time.time() - time.mktime(time.strptime(date[:10], "%Y-%m-%d"))) / 86400)
    except (TypeError, ValueError):
        return None


def towards(con, lon, lat, facing, skip=()):
    """The next named place in a direction, or the compass direction."""
    x0, y0, x1, y1 = geo.around(lon, lat, 5000)
    best = None
    for r in con.execute("SELECT p.name, p.lon, p.lat, p.importance FROM place_box b JOIN place p ON p.id=b.id "
                         "WHERE b.x1>=? AND b.x0<=? AND b.y1>=? AND b.y0<=? AND p.importance>=0.3", (x0, x1, y0, y1)):
        d = geo.dist_m(lon, lat, r["lon"], r["lat"])
        if d < 150 or r["name"] in skip or abs(angle(facing, bearing((lon, lat), (r["lon"], r["lat"])))) > 35:
            continue
        cost = d / (0.3 + r["importance"])
        if best is None or cost < best[0]:
            best = (cost, r["name"])
    return best[1] if best else compass(facing)


def view(con, way_id, pos, sense, brief):
    """Everything street view shows at one spot. `brief` turns media rows into plain dicts."""
    w, pts = _way(con, way_id)
    if w is None:
        return None
    total = geo.length_m(pts)
    pos = max(0.0, min(total, pos))
    lon, lat, b = along(pts, pos)
    facing = b if sense > 0 else (b + 180) % 360
    looks = {"up": [], "down": [], "left": [], "right": [], "any": []}
    x0, y0, x1, y1 = geo.around(lon, lat, NEAR)
    rows = con.execute(
        "SELECT m.*, w.road_id AS rid FROM media_box b JOIN media m ON m.id=b.id JOIN way w ON w.id=m.way_id "
        "WHERE b.x1>=? AND b.x0<=? AND b.y1>=? AND b.y0<=? AND m.kind IN ('photo','video','link') "
        "AND m.precision='spot' AND m." + SHOWN,
        (x0, x1, y0, y1)).fetchall()
    for r in rows:
        if r["way_id"] != way_id and (w["road_id"] is None or r["rid"] != w["road_id"]):
            continue
        d = geo.dist_m(lon, lat, r["lon"], r["lat"])
        if d > NEAR:
            continue
        old = age_days(r["seen_at"])
        # At the spot itself the newest picture comes first; pictures further off come after, nearest first.
        days = 1e6 if old is None else round(old)
        item = dict(brief(r), dist_m=round(d), age_days=None if old is None else days,
                    order=(0, days, d) if d <= HERE else (1, d, days))
        if r["pano"]:
            for name, add in (("up", 0), ("right", 90), ("down", 180), ("left", -90)):
                # How far round the picture to look, 0 to 1, for a full-circle photo.
                turn = None if r["heading"] is None else ((facing + add - r["heading"]) / 360 + 0.5) % 1
                looks[name].append(dict(item, turn=turn))
        elif r["heading"] is not None:
            looks[look_of(r["heading"], facing)].append(item)
        elif r["side"] in FLIP and r["way_id"] == way_id:
            looks[r["side"] if sense > 0 else FLIP[r["side"]]].append(item)
        else:
            looks["any"].append(item)
    for k in looks:
        looks[k] = sorted(looks[k], key=lambda m: m["order"])[:12]
    problems = []
    for r in con.execute(
            "SELECT * FROM report WHERE way_id=? AND state='open' AND " + SHOWN + " AND ABS(pos_m-?) < "
            "CASE precision WHEN 'spot' THEN 60 ELSE 100000 END ORDER BY level DESC, seen_at DESC", (way_id, pos)):
        side = r["side"] if sense > 0 or r["side"] not in FLIP else FLIP[r["side"]]
        problems.append(dict(r, side=side, ahead_m=round((r["pos_m"] - pos) * sense)))
    nearest = None
    if not any(looks.values()):
        q = ("SELECT m.way_id, m.pos_m, m.lon, m.lat FROM media m JOIN way w ON w.id=m.way_id WHERE m.pos_m IS NOT NULL "
             "AND m.precision='spot' AND m.kind IN ('photo','video','link') AND m." + SHOWN + " AND " + ("w.road_id=?" if w["road_id"] else "w.id=?"))
        for r in con.execute(q, (w["road_id"] or way_id,)):
            d = geo.dist_m(lon, lat, r["lon"], r["lat"])
            if nearest is None or d < nearest["dist_m"]:
                nearest = dict(way=r["way_id"], pos=r["pos_m"], dist_m=round(d))
    return dict(
        way=way_id, pos=round(pos, 1), sense=sense, lon=lon, lat=lat, facing=round(facing), length_m=round(total),
        name=w["name"], name_ne=w["name_ne"], ref=w["ref"], road=w["road_id"], unit=w["unit_id"],
        **{"class": w["class"]}, surface=w["surface"], smoothness=w["smoothness"], lanes=w["lanes"], width=w["width"],
        sidewalk=w["sidewalk"] if sense > 0 or w["sidewalk"] not in FLIP else FLIP[w["sidewalk"]],
        lit=w["lit"], bridge=bool(w["bridge"]), building=w["state"] == "construction",
        oneway=(w["oneway"] or 0) * sense, looks=looks, problems=problems, nearest=nearest,
        towards={"up": towards(con, lon, lat, facing), "down": towards(con, lon, lat, (facing + 180) % 360)},
        sides={"left": compass(facing - 90), "right": compass(facing + 90)},
        turns=turns(con, way_id, pos, facing))

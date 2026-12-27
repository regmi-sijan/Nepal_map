"""Driving routes over the stored network (A* search)."""
from __future__ import annotations

import heapq

from . import db, geo, matcher

LOCAL_M = 6000  # near the start and end use every road; further out only the bigger ones
TOP = max(db.SPEED.values()) / 3.6  # m/s, for the "at least this long" estimate
MAX_STEPS = 400_000
EDGES = ("SELECT e.* FROM edge e JOIN way w ON w.id=e.way_id WHERE COALESCE(w.state,'')<>'construction' AND e.")


def _edges_at(con, wid, seg):
    for e in con.execute("SELECT * FROM edge WHERE way_id=?", (wid,)):
        if e["i0"] <= seg < e["i1"]:
            return e


def _attach(con, lon, lat):
    """Snap a point to the road and list the junctions reachable from it."""
    near = None
    for reach in (300, 2500, 25_000):
        near = near or matcher.nearest_way(con, lon, lat, reach, db.DRIVABLE_MAX, exact_only=reach < 25_000, finished=True)
    if near is None:
        return None
    _, x, y, w = near
    pts = geo.unpack(w["geom"])
    _, x, y, seg = geo.snap(lon, lat, pts)
    e = _edges_at(con, w["id"], seg)
    back = [(x, y)] + pts[e["i0"]:seg + 1][::-1]  # towards u
    ahead = [(x, y)] + pts[seg + 1:e["i1"] + 1]  # towards v
    return dict(edge=e, x=x, y=y, back=back, ahead=ahead, speed=db.SPEED[w["rank"]] / 3.6, off=near[0], rough=w["src"] == "starter")


def find(con, a, b):
    """a, b: (lon, lat). Returns the route as GeoJSON with distance and a rough time."""
    A, B = _attach(con, *a), _attach(con, *b)
    if not A or not B:
        return {"found": False, "why": "There is no stored road near one of the points. Zoom in there to load its streets."}
    goal = {}  # junction -> (extra seconds, extra metres, line)
    e = B["edge"]
    if e["oneway"] >= 0:
        goal[e["u"]] = B["back"]
    if e["oneway"] <= 0:
        goal[e["v"]] = B["ahead"]
    where = {}

    def pos(n):
        if n not in where:
            r = con.execute("SELECT lon, lat FROM node WHERE id=?", (n,)).fetchone()
            where[n] = (r[0], r[1])
        return where[n]

    def guess(n):
        return geo.dist_m(*pos(n), B["x"], B["y"]) / TOP

    best, came, heap = {}, {}, []
    e = A["edge"]
    starts = []
    if e["oneway"] <= 0:
        starts.append((e["u"], A["back"]))
    if e["oneway"] >= 0:
        starts.append((e["v"], A["ahead"]))
    for n, line in starts:
        t = geo.length_m(line) / A["speed"]
        if t < best.get(n, 1e18):
            best[n], came[n] = t, (None, line)
            heapq.heappush(heap, (t + guess(n), t, n))
    answer = None
    if A["edge"]["id"] == B["edge"]["id"]:  # both points on the same stretch
        ia, ib = A["edge"]["i0"] + len(A["back"]) - 2, B["edge"]["i0"] + len(B["back"]) - 2
        pts = geo.unpack(con.execute("SELECT geom FROM way WHERE id=?", (e["way_id"],)).fetchone()[0])
        ahead = (ib, geo.dist_m(*pts[ib], B["x"], B["y"])) >= (ia, geo.dist_m(*pts[ia], A["x"], A["y"]))
        if (ahead and e["oneway"] >= 0) or (not ahead and e["oneway"] <= 0):
            mid = pts[ia + 1:ib + 1] if ahead else pts[ib + 1:ia + 1][::-1]
            line = [(A["x"], A["y"]), *mid, (B["x"], B["y"])]
            answer = (geo.length_m(line) / A["speed"], None, line)
    done, steps = set(), 0
    while heap:
        f, t, n = heapq.heappop(heap)
        if answer and f >= answer[0]:
            break
        if n in done:
            continue
        done.add(n)
        steps += 1
        if steps > MAX_STEPS:
            break
        if n in goal:
            total = t + geo.length_m(goal[n]) / B["speed"]
            if answer is None or total < answer[0]:
                answer = (total, n, goal[n][::-1])
        p = pos(n)
        near = min(geo.dist_m(*p, A["x"], A["y"]), geo.dist_m(*p, B["x"], B["y"])) < LOCAL_M
        rank = db.DRIVABLE_MAX if near else 4
        for sql, fwd in ((EDGES + "u=?", True), (EDGES + "v=?", False)):
            for e in con.execute(sql, (n,)):
                if e["rank"] > rank or (e["oneway"] == (-1 if fwd else 1)):
                    continue
                m = e["v"] if fwd else e["u"]
                t2 = t + e["length_m"] / (db.SPEED[e["rank"]] / 3.6)
                if t2 < best.get(m, 1e18):
                    best[m], came[m] = t2, (n, (e["way_id"], e["i0"], e["i1"], fwd))
                    heapq.heappush(heap, (t2 + guess(m), t2, m))
    if answer is None:
        return {"found": False, "why": "The stored roads don't connect these two points yet. "
                                       "Load the full map, or zoom in along the way to load more streets."}
    seconds, n, tail = answer
    legs, rough = [tail], A["rough"] or B["rough"]
    while n is not None:
        prev, how = came[n]
        if prev is None:
            legs.append(how)
        else:
            wid, i0, i1, fwd = how
            w = con.execute("SELECT geom, src FROM way WHERE id=?", (wid,)).fetchone()
            rough = rough or w["src"] == "starter"
            pts = geo.unpack(w["geom"])[i0:i1 + 1]
            legs.append(pts if fwd else pts[::-1])
        n = prev
    line = [p for leg in reversed(legs) for p in leg]
    line = [p for i, p in enumerate(line) if i == 0 or p != line[i - 1]]
    return {"found": True, "length_m": round(geo.length_m(line)), "seconds": round(seconds), "steps": steps, "approx": rough,
            "geometry": {"type": "LineString", "coordinates": line}}

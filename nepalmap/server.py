"""The local API and web page. Answers only this computer (127.0.0.1).

GET  /tiles/base/{z}/{x}/{y}      roads, places and borders for one map square
GET  /tiles/media/{z}/{x}/{y}     photo and video bubbles for one map square
GET  /api/region?bbox=w,s,e,n     the same region as GeoJSON, for your own code
GET  /api/at?lat=&lon=            what is here: city, road, places, media
GET  /api/areas                   provinces, districts and municipalities
GET  /api/area/{id}               one municipality and its roads
GET  /api/road/{id}               one road: line, cities it passes, media
GET  /api/route?from=lat,lon&to=lat,lon
GET  /api/street?way=&pos=&sense=  street view at one spot: up, down, left and right
GET  /api/step?way=&pos=&sense=&by=   the same after moving along the street
GET  /api/updates?days=           recent road problems and fixes
GET  /api/inspect                 what a person should check, and why
GET  /api/search?q=   /api/stats   /api/watch   /api/sources   /api/picture/{id}
POST /api/load     {bbox}         fetch street detail for a region not stored yet
POST /api/explore  {lat,lon} | {unit} | {road}     send the agent
POST /api/link     {url,lat,lon,note}              attach a public post by hand
POST /api/problem  {way,pos,side,kind,level,note}  report a problem yourself
POST /api/media/{id}   {status, lat, lon, way, pos, side}
POST /api/report/{id}  {status, state, kind, level, side, lat, lon}
POST /api/watch    {unit | road, on}   POST /api/check {}   look at every source now
GET  /api/hashtags   POST /api/hashtag {tag, on}
GET  /api/file/{id}  a photo or clip from the storage folder   POST /api/inbox {}   read your own new files now
"""
from __future__ import annotations

import gzip
import json
import mimetypes
import re
import sys
import threading
import time
import traceback
from collections import OrderedDict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from . import (agent, ai, db, geo, hashtags, inbox, locator, matcher, mvt, net, problems, roads, route, sources, storage, street,
               visual)

WEB = db.ROOT / "web"
mimetypes.add_type("text/javascript", ".mjs")
mimetypes.add_type("font/woff2", ".woff2")
SHOWN = "status IN ('auto','accepted')"
LINK_SITES = {"facebook.com": "Facebook", "fb.watch": "Facebook", "instagram.com": "Instagram", "tiktok.com": "TikTok",
              "youtube.com": "YouTube", "youtu.be": "YouTube"}


class Redirect(str):
    """An address to send the browser on to."""


class Bad(Exception):
    def __init__(self, msg, code=400):
        super().__init__(msg)
        self.code = code


def number(v, lo, hi, name):
    try:
        v = float(v)
    except (TypeError, ValueError):
        raise Bad(f"{name} must be a number")
    if not lo <= v <= hi:
        raise Bad(f"{name} must be between {lo} and {hi}")
    return v


def point(lat, lon):
    return number(lon, -180, 180, "lon"), number(lat, -85, 85, "lat")


def box(v):
    parts = v.split(",") if isinstance(v, str) else v
    if not isinstance(parts, (list, tuple)) or len(parts) != 4:
        raise Bad("bbox must be west,south,east,north")
    w, s, e, n = (number(p, -180, 180, "bbox") for p in parts)
    if w >= e or s >= n:
        raise Bad("bbox must be west,south,east,north")
    return w, s, e, n


def media_brief(r):
    own = f"/api/file/{r['id']}" if r["file"] or r["preview"] else None
    thumb = f"{own}?small=1" if r["preview"] or (r["file"] and r["kind"] == "photo") else f"/api/picture/{r['id']}" if r["source"] == "Mapillary" else r["thumb"]
    clip = f"/api/file/{r['clip']}#t={r['clip_at']:.0f}" if r["clip"] else own if r["kind"] == "video" and r["file"] else None
    return dict(id=r["id"], source=r["source"], kind=r["kind"], title=r["title"], descr=r["descr"],
                url=(own or "#") if r["source"] == "My files" else r["url"], thumb=thumb, clip=clip, author=r["author"], license=r["license"],
                license_url=r["license_url"], taken_at=r["taken_at"], lon=r["lon"], lat=r["lat"], confidence=r["confidence"], method=r["method"],
                status=r["status"], why=r["why"], way=r["way_id"], pos=r["pos_m"], side=r["side"], precision=r["precision"], pano=bool(r["pano"]),
                kept=bool(r["file"]))


def media_rows(rows):
    return [media_brief(r) for r in rows]


def report_brief(con, r):
    """A report with the street and city names a person needs."""
    w = con.execute("SELECT name, ref, road_id, class FROM way WHERE id=?", (r["way_id"],)).fetchone() if r["way_id"] else None
    chain = roads.areas(con).chain(r["unit_id"])
    return dict(id=r["id"], kind=r["kind"], label=problems.KINDS.get(r["kind"], r["kind"]), level=r["level"], state=r["state"], side=r["side"],
                way=r["way_id"], pos=r["pos_m"], lon=r["lon"], lat=r["lat"], precision=r["precision"], seen_at=r["seen_at"], status=r["status"],
                flag=r["flag"], flag_text=locator.FLAGS.get(r["flag"]), note=r["note"], source=r["source"], confidence=r["confidence"],
                url=f"/api/file/{r['media_id']}" if r["source"] == "My files" else r["url"],
                street=(w["name"] or w["ref"]) if w else None, street_class=w["class"] if w else None, city=chain[0]["name"] if chain else None,
                district=chain[1]["name"] if len(chain) > 1 else None)


def media_near(con, lon, lat, reach, limit=60):
    x0, y0, x1, y1 = geo.around(lon, lat, reach)
    rows = con.execute(f"SELECT m.* FROM media_box b JOIN media m ON m.id=b.id WHERE b.x1>=? AND b.x0<=? "
                       f"AND b.y1>=? AND b.y0<=? AND m.{SHOWN}", (x0, x1, y0, y1)).fetchall()
    rows = [(geo.dist_m(lon, lat, r["lon"], r["lat"]), r) for r in rows]
    rows = sorted((r for r in rows if r[0] <= reach), key=lambda r: r[0])
    return [dict(m, dist_m=round(d)) for (d, _), m in zip(rows[:limit], media_rows([r for _, r in rows[:limit]]))]


# ---- API -----------------------------------------------------------------

def api_stats(con, q):
    one = lambda sql: con.execute(sql).fetchone()[0] or 0  # noqa: E731
    return {
        "roads": db.meta(con, "roads"), "roads_date": db.meta(con, "roads_date"),
        "version": int(db.meta(con, "version", 0)), "media_version": int(db.meta(con, "media_version", 0)),
        "road_pieces": one("SELECT COUNT(*) FROM way"), "km": round(one("SELECT SUM(length_m) FROM way") / 1000),
        "junctions": one("SELECT COUNT(*) FROM node"), "named_roads": one("SELECT COUNT(*) FROM road WHERE name IS NOT NULL OR ref IS NOT NULL"),
        "media": one(f"SELECT COUNT(*) FROM media WHERE {SHOWN}"),
        "to_check": len(inspect_ids(con)[0]) + len(inspect_ids(con)[1]),
        "open_problems": one(f"SELECT COUNT(*) FROM report WHERE state='open' AND {SHOWN}"), "watched_at": db.meta(con, "watched_at"),
        "eyes": agent_eyes(), "compares": visual.ready()}


def api_region(con, q):
    w, s, e, n = b = box(q.get("bbox", ""))
    rank = int(number(q.get("max_rank", 7), 0, 7, "max_rank"))
    limit = int(number(q.get("limit", 5000), 1, 20000, "limit"))
    feats = []
    for r in con.execute("SELECT w.* FROM way_box b JOIN way w ON w.id=b.id WHERE b.x1>=? AND b.x0<=? AND b.y1>=? "
                         "AND b.y0<=? AND b.r0<=? ORDER BY w.rank LIMIT ?", (w, e, s, n, rank, limit + 1)):
        feats.append({"type": "Feature", "id": r["id"],
                      "geometry": {"type": "LineString", "coordinates": geo.unpack(r["geom"])},
                      "properties": {"layer": "road", "class": r["class"], "name": r["name"], "name_ne": r["name_ne"],
                                     "ref": r["ref"], "surface": r["surface"], "road_id": r["road_id"],
                                     "city_id": r["unit_id"], "length_m": round(r["length_m"], 1), "source": r["src"]}})
    more = len(feats) > limit
    feats = feats[:limit]
    for r in con.execute("SELECT p.* FROM place_box b JOIN place p ON p.id=b.id WHERE b.x1>=? AND b.x0<=? AND b.y1>=? "
                         "AND b.y0<=? LIMIT ?", (w, e, s, n, limit)):
        feats.append({"type": "Feature", "geometry": {"type": "Point", "coordinates": [r["lon"], r["lat"]]},
                      "properties": {"layer": "place", "name": r["name"], "name_ne": r["name_ne"], "kind": r["kind"]}})
    for m in media_rows(con.execute(f"SELECT m.* FROM media_box b JOIN media m ON m.id=b.id WHERE b.x1>=? AND b.x0<=? "
                                    f"AND b.y1>=? AND b.y0<=? AND m.{SHOWN} LIMIT ?", (w, e, s, n, limit))):
        feats.append({"type": "Feature", "geometry": {"type": "Point", "coordinates": [m["lon"], m["lat"]]},
                      "properties": dict(m, layer="media")})
    return {"type": "FeatureCollection", "bbox": b, "truncated": more,
            "not_loaded_yet": len(roads.missing_cells(con, b)) if (e - w) * (n - s) < 0.25 else None, "features": feats}


def road_brief(con, r):
    return dict(id=r["id"], name=r["name"], name_ne=r["name_ne"], ref=r["ref"], rank=r["rank"], length_m=round(r["length_m"]))


def api_at(con, q):
    lon, lat = point(q.get("lat"), q.get("lon"))
    index = roads.areas(con)
    unit = index.unit_at(lon, lat)
    if unit is None:
        return {"outside": True, "lat": lat, "lon": lon}
    near = None
    for reach in (60, 400, 3000):
        near = near or matcher.nearest_way(con, lon, lat, reach, exact_only=reach < 3000)
    out = {"lat": lat, "lon": lon, "area": [dict(id=a["id"], name=a["name"], type=a["type"]) for a in index.chain(unit)]}
    if near:
        d, x, y, w = near
        out["road"] = dict(way_id=w["id"], pos=round(street.project(geo.unpack(w["geom"]), lon, lat)[1], 1), building=w["state"] == "construction", road_id=w["road_id"], name=w["name"], name_ne=w["name_ne"], ref=w["ref"],
                           **{"class": w["class"]}, rank=w["rank"], surface=w["surface"], oneway=w["oneway"],
                           dist_m=round(d), lon=x, lat=y, approx=w["src"] == "starter")
    spots = []
    x0, y0, x1, y1 = geo.around(lon, lat, 2500)
    for r in con.execute("SELECT p.* FROM place_box b JOIN place p ON p.id=b.id WHERE b.x1>=? AND b.x0<=? AND b.y1>=? AND b.y0<=?",
                         (x0, x1, y0, y1)):
        spots.append(dict(name=r["name"], name_ne=r["name_ne"], kind=r["kind"], lon=r["lon"], lat=r["lat"],
                          dist_m=round(geo.dist_m(lon, lat, r["lon"], r["lat"]))))
    out["places"] = sorted(spots, key=lambda s: s["dist_m"])[:6]
    for reach in (300, 1000, 5000):
        out["media"], out["reach_m"] = media_near(con, lon, lat, reach), reach
        if len(out["media"]) >= 4:
            break
    out["not_loaded_yet"] = bool(roads.missing_cells(con, (lon - 1e-4, lat - 1e-4, lon + 1e-4, lat + 1e-4)))
    return out


def api_areas(con, q):
    media = dict(con.execute(f"SELECT unit_id, COUNT(*) FROM media WHERE {SHOWN} GROUP BY unit_id").fetchall())
    return [dict(id=r["id"], level=r["level"], type=r["type"], name=r["name"], parent=r["parent"],
                 media=media.get(r["id"], 0)) for r in con.execute("SELECT * FROM area ORDER BY name")]


def api_area(con, q, aid):
    a = con.execute("SELECT * FROM area WHERE id=?", (aid,)).fetchone()
    if a is None:
        raise Bad("No such area", 404)
    b = con.execute("SELECT x0,y0,x1,y1 FROM area_box WHERE id=?", (aid,)).fetchone()
    out = dict(id=a["id"], name=a["name"], type=a["type"], level=a["level"], lon=a["lon"], lat=a["lat"], bbox=list(b) if b else None,
               chain=[dict(id=x["id"], name=x["name"], type=x["type"]) for x in roads.areas(con).chain(aid)][1:])
    if a["level"] == "unit":
        out["roads"] = [road_brief(con, r) for r in con.execute(
            "SELECT r.id, r.name, r.name_ne, r.ref, r.rank, SUM(w.length_m) AS length_m FROM way w JOIN road r ON r.id=w.road_id "
            "WHERE w.unit_id=? GROUP BY r.id ORDER BY r.rank, length_m DESC", (aid,))]
        out["unnamed"] = dict(con.execute("SELECT COUNT(*) AS pieces, COALESCE(SUM(length_m),0) AS length_m FROM way "
                                          "WHERE unit_id=? AND road_id IS NULL", (aid,)).fetchone())
        out["media"] = media_rows(con.execute(
            f"SELECT * FROM media WHERE unit_id=? AND {SHOWN} ORDER BY confidence DESC, id LIMIT 60", (aid,)))
        out["problems"] = [report_brief(con, r) for r in con.execute(
            f"SELECT * FROM report WHERE unit_id=? AND state='open' AND {SHOWN} ORDER BY level DESC, seen_at DESC LIMIT 40", (aid,))]
        out["loaded"] = round(roads.share_loaded(con, aid, (b["x0"], b["y0"], b["x1"], b["y1"])), 2)
    return out


def api_road(con, q, rid):
    r = con.execute("SELECT * FROM road WHERE id=?", (rid,)).fetchone()
    if r is None:
        raise Bad("No such road", 404)
    ways = con.execute("SELECT id, unit_id, length_m, class, surface, geom FROM way WHERE road_id=?", (rid,)).fetchall()
    tol = 0.0003 if len(ways) > 400 else 0.00003
    lines = [geo.simplify(geo.unpack(w["geom"]), tol) for w in ways]
    boxes = [geo.bbox(l) for l in lines]
    index, along, surface = roads.areas(con), {}, {}
    for w in ways:
        along[w["unit_id"]] = along.get(w["unit_id"], 0) + w["length_m"]
        surface[w["surface"] or "not recorded"] = surface.get(w["surface"] or "not recorded", 0) + w["length_m"]
    out = road_brief(con, r)
    out.update(
        geometry={"type": "MultiLineString", "coordinates": lines},
        bbox=[min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes)],
        cities=[dict(id=u, name=index.info[u]["name"], length_m=round(m)) for u, m in
                sorted(along.items(), key=lambda t: -t[1]) if u],
        problems=[report_brief(con, r) for r in con.execute(
            f"SELECT r.* FROM report r JOIN way w ON w.id=r.way_id WHERE w.road_id=? AND r.state='open' AND r.{SHOWN} "
            "ORDER BY r.level DESC, r.seen_at DESC LIMIT 40", (rid,))],
        surface={k: round(v) for k, v in sorted(surface.items(), key=lambda t: -t[1])},
        media=media_rows(con.execute(f"SELECT m.* FROM media m JOIN way w ON w.id=m.way_id WHERE w.road_id=? AND m.{SHOWN} LIMIT 60", (rid,))))
    return out


def api_search(con, q):
    return matcher.gazetteer(con).search(q.get("q", "")[:100])


def api_route(con, q):
    def pt(v):
        parts = (v or "").split(",")
        if len(parts) != 2:
            raise Bad("from and to must be lat,lon")
        return point(*parts)
    return route.find(con, pt(q.get("from")), pt(q.get("to")))


# ---- Street view ---------------------------------------------------------

def _street(con, way, pos, sense):
    v = street.view(con, way, pos, sense, media_brief)
    if v is None:
        raise Bad("That street isn't stored any more", 404)
    v["problems"] = [dict(report_brief(con, p), side=p["side"], ahead_m=p["ahead_m"]) for p in v["problems"]]
    v["area"] = [dict(id=a["id"], name=a["name"], type=a["type"]) for a in roads.areas(con).chain(v["unit"])]
    return v


def api_street(con, q):
    if "way" in q:
        return _street(con, whole(q["way"], "way"), number(q.get("pos", 0), 0, 1e6, "pos"), -1 if q.get("sense") == "-1" else 1)
    lon, lat = point(q.get("lat"), q.get("lon"))
    near = matcher.nearest_way(con, lon, lat, 150)
    if near is None:
        return {"none": True, "why": "No street is stored here yet. Zoom in to load it."}
    _, pos, _, _ = street.project(geo.unpack(near[3]["geom"]), lon, lat)
    return _street(con, near[3]["id"], pos, 1)


def api_step(con, q):
    way = whole(q.get("way"), "way")
    if con.execute("SELECT 1 FROM way WHERE id=?", (way,)).fetchone() is None:
        raise Bad("That street isn't stored any more", 404)
    way, pos, sense, end = street.advance(con, way, number(q.get("pos", 0), 0, 1e6, "pos"), -1 if q.get("sense") == "-1" else 1,
                                          number(q.get("by", 25), -2000, 2000, "by"))
    return dict(_street(con, way, pos, sense), end=end)


def api_file(con, q, mid):
    """A photo or clip from the storage folder. When the folder is away, the copy on the web."""
    r = con.execute("SELECT * FROM media WHERE id=?", (mid,)).fetchone()
    if r is None:
        raise Bad("No such file", 404)
    path = (storage.inside(r["preview"]) if "small" in q else None) or storage.inside(r["file"]) or storage.inside(r["preview"])
    if path:
        return path
    if r["source"] == "Mapillary" or (r["thumb"] or "").startswith("https://"):
        return api_picture(con, q, mid)
    raise Bad("The storage folder isn't reachable. Start Google Drive, or plug in the drive.", 503)


def api_picture(con, q, mid):
    r = con.execute("SELECT source, source_id, thumb FROM media WHERE id=?", (mid,)).fetchone()
    url = sources.mapillary_picture(r["source_id"]) if r and r["source"] == "Mapillary" else r and r["thumb"]
    if not url:
        raise Bad("No picture", 404)
    return Redirect(url)


# ---- Changes and inspection ----------------------------------------------

def api_updates(con, q):
    days = number(q.get("days", 7), 0.1, 400, "days")
    rows = con.execute(f"SELECT * FROM report WHERE seen_at>=? AND state<>'replaced' AND {SHOWN} ORDER BY seen_at DESC, level DESC LIMIT 200",
                       (sources.nepal_now(days),)).fetchall()
    return [report_brief(con, r) for r in rows]


def inspect_ids(con):
    reports = [r[0] for r in con.execute(
        "SELECT id FROM report WHERE state<>'replaced' AND status<>'rejected' AND (status='review' OR flag IS NOT NULL) "
        "ORDER BY flag='alert', level DESC, seen_at DESC LIMIT 300")]
    media = [r[0] for r in con.execute(
        "SELECT m.id FROM media m WHERE m.checked IS NULL AND m.status<>'rejected' AND (m.status='review' OR m.flag IS NOT NULL) "
        "AND NOT EXISTS (SELECT 1 FROM report r WHERE r.media_id=m.id AND r.status<>'rejected' AND r.flag IS NOT NULL) "
        "ORDER BY m.seen_at DESC LIMIT 300")]
    return reports, media


def api_inspect(con, q):
    out, (reports, media) = [], inspect_ids(con)
    for i in reports[:40]:
        r = con.execute("SELECT * FROM report WHERE id=?", (i,)).fetchone()
        m = con.execute("SELECT * FROM media WHERE id=?", (r["media_id"],)).fetchone() if r["media_id"] else None
        out.append(dict(report_brief(con, r), what="report", options=json.loads(r["options"] or "[]"), media=media_brief(m) if m else None))
    for i in media[:40]:
        m = con.execute("SELECT * FROM media WHERE id=?", (i,)).fetchone()
        flag = m["flag"] or "place"
        out.append(dict(media_brief(m), what="media", options=json.loads(m["options"] or "[]"), flag=flag,
                        flag_text=locator.FLAGS.get(flag), guess=json.loads(m["guess"] or "null")))
    return {"items": out, "more": max(0, len(reports) - 40) + max(0, len(media) - 40)}


def api_report(con, q, rid):
    r = con.execute("SELECT * FROM report WHERE id=?", (rid,)).fetchone()
    if r is None:
        raise Bad("No such report", 404)
    return report_brief(con, r)


def api_watch(con, q):
    return [dict(r) for r in con.execute("SELECT * FROM watch ORDER BY added")]


def api_hashtags(con, q):
    return [dict(r) for r in con.execute("SELECT * FROM hashtag WHERE state<>'noticed' ORDER BY state='on' DESC, useful DESC, tier DESC, shown")]


def api_sources(con, q):
    return {"storage": storage.state(con), "reads_files": inbox.ready(),"feeds": [dict(r) for r in con.execute("SELECT * FROM feed ORDER BY name")], "watched_at": db.meta(con, "watched_at"),
            "every_hours": sources.config("check_every_hours", 3), "eyes": agent_eyes(), "compares": visual.ready(),
            "off": [n for k, n in (("youtube_api_key", "YouTube"), ("mapillary_token", "Mapillary"), ("facebook_token", "Facebook pages"),
                                   ("instagram_token", "Instagram")) if not sources.config(k)]}


_eyes = [0.0, None]


def agent_eyes():
    """Name of the AI that looks at pictures, remembered for a minute."""
    if time.monotonic() - _eyes[0] > 60 or not _eyes[0]:
        e = ai.open_eyes()
        _eyes[:] = [time.monotonic(), e.model if e and e.can_see else None]
    return _eyes[1]


def whole(v, name):
    try:
        return int(v)
    except (TypeError, ValueError):
        raise Bad(f"{name} must be a whole number")


def one_of(v, allowed, name):
    if v not in allowed:
        raise Bad(f"{name} must be one of: {', '.join(str(a) for a in allowed)}")
    return v


def _spot(con, body):
    """Where a person says something is: a street position, or a point that is snapped to the nearest street."""
    if "way" in body:
        w = con.execute("SELECT * FROM way WHERE id=?", (whole(body["way"], "way"),)).fetchone()
        if w is None:
            raise Bad("That street isn't stored any more", 404)
        pos = number(body.get("pos", 0), 0, 1e6, "pos")
        lon, lat, _ = street.along(geo.unpack(w["geom"]), pos)
        return dict(lon=lon, lat=lat, way_id=w["id"], pos_m=pos, unit_id=w["unit_id"], side=None, precision="spot")
    lon, lat = point(body.get("lat"), body.get("lon"))
    unit = roads.areas(con).unit_at(lon, lat)
    if unit is None:
        raise Bad("That point is outside Nepal")
    at = street.attach(con, lon, lat, reach=60)
    return dict(lon=lon, lat=lat, unit_id=unit, way_id=at and at["way_id"], pos_m=at and at["pos_m"], side=at and at["side"],
                precision="spot" if at else "area")


def post_load(con, body):
    b = box(body.get("bbox"))
    r = roads.load_region(con, *b)
    if r["ways"]:
        agent.replace_all(con, b)
    return r


_agent = threading.Lock()


def post_explore(con, body):
    if not _agent.acquire(blocking=False):
        raise Bad("The agent is already searching. Try again when it finishes.", 409)
    try:
        a = agent.Agent(con, say=lambda m: print("agent:", m, flush=True))
        force = bool(body.get("force"))
        try:
            if "unit" in body:
                return a.explore_unit(int(body["unit"]), force)
            if "road" in body:
                return a.explore_road(int(body["road"]), force)
        except KeyError:
            raise Bad("No such place", 404)
        lon, lat = point(body.get("lat"), body.get("lon"))
        if roads.areas(con).unit_at(lon, lat) is None:
            raise Bad("That point is outside Nepal")
        spot = matcher.nearest_place(con, lon, lat, 400)
        return a.explore(spot[1]["name"] if spot else f"Point {lat:.4f}, {lon:.4f}", lon, lat, 800, force=force)
    finally:
        _agent.release()


def post_link(con, body):
    lon, lat = point(body.get("lat"), body.get("lon"))
    unit = roads.areas(con).unit_at(lon, lat)
    if unit is None:
        raise Bad("That point is outside Nepal")
    url = str(body.get("url", "")).strip()
    parts = urlsplit(url)
    if parts.scheme != "https" or "." not in parts.netloc or len(url) > 500:
        raise Bad("Paste a full link that starts with https://")
    host = parts.netloc.lower().split(":")[0]
    source = next((n for h, n in LINK_SITES.items() if host == h or host.endswith("." + h)), "Link")
    at, spot = _spot(con, body), matcher.nearest_place(con, lon, lat)
    note = " ".join(str(body.get("note") or "").split())[:200]
    side = body.get("side") if body.get("side") in ("left", "right") else at["side"]
    it = sources.item(source, url, "link", note or (f"{source} post" if source != "Link" else host), url,
                      lon=at["lon"], lat=at["lat"], seen_at=sources.nepal_now())
    agent.store(con, it, dict(at, side=side, place_id=spot[1]["id"] if spot else None, confidence=1.0, method="added by you",
                              status="accepted", why="Added by you", flag=None))
    return {"ok": True, "source": source}


def _touch(con):
    agent.changed(con)
    return {"ok": True}


def post_media(con, body, mid):
    m = con.execute("SELECT * FROM media WHERE id=?", (mid,)).fetchone()
    if m is None:
        raise Bad("No such item", 404)
    new = {"status": one_of(body.get("status"), ("accepted", "rejected"), "status"), "checked": sources.nepal_now(), "flag": None}
    if "lat" in body or "way" in body:
        new.update({k: v for k, v in _spot(con, body).items()}, method="checked by you", why="Placed by you", confidence=1.0)
    if body.get("side") in ("left", "right"):
        new["side"] = body["side"]
    if new["status"] == "accepted" and m["lon"] is None and "lon" not in new:
        raise Bad("First choose where this is")
    bad = body.get("kind") if body.get("kind") not in (None, "none") else None
    if bad:
        one_of(bad, tuple(problems.KINDS), "kind")
        one_of(body.get("level", 2), (1, 2, 3), "level")
    with db.WRITE, con:
        con.execute(f"UPDATE media SET {','.join(k + '=?' for k in new)} WHERE id=?", (*new.values(), mid))
        if "lon" in new:
            con.execute("INSERT OR REPLACE INTO media_box VALUES(?,?,?,?,?)", (mid, new["lon"], new["lon"], new["lat"], new["lat"]))
        _touch(con)
    if bad and new["status"] == "accepted":
        m = con.execute("SELECT * FROM media WHERE id=?", (mid,)).fetchone()
        agent.settle(con, dict({k: m[k] for k in ("way_id", "pos_m", "side", "unit_id", "lon", "lat", "precision", "seen_at", "source", "url")},
                               key=f"{m['source']}:{m['source_id']}", media_id=mid, kind=bad, level=body.get("level", 2), state="open", confidence=1.0,
                               status="accepted", note=(m["descr"] or m["title"] or "")[:240]))
    return {"ok": True}


def post_report(con, body, rid):
    r = con.execute("SELECT * FROM report WHERE id=?", (rid,)).fetchone()
    if r is None:
        raise Bad("No such report", 404)
    new = {}
    if "status" in body:
        new.update(status=one_of(body["status"], ("accepted", "rejected"), "status"), flag=None)
    if "state" in body:
        new["state"] = one_of(body["state"], ("open", "fixed"), "state")
    if "kind" in body:
        new["kind"] = one_of(body["kind"], tuple(problems.KINDS), "kind")
    if "level" in body:
        new["level"] = one_of(body["level"], (1, 2, 3), "level")
    if "lat" in body or "way" in body:
        new.update(_spot(con, body))
    if "side" in body:
        new["side"] = one_of(body["side"], ("left", "right", "both", None), "side")
    if not new:
        raise Bad("Nothing to change")
    with db.WRITE, con:
        con.execute(f"UPDATE report SET {','.join(k + '=?' for k in new)} WHERE id=?", (*new.values(), rid))
        if "lon" in new:
            con.execute("INSERT OR REPLACE INTO report_box VALUES(?,?,?,?,?)", (rid, new["lon"], new["lon"], new["lat"], new["lat"]))
        now = con.execute("SELECT * FROM report WHERE id=?", (rid,)).fetchone()
        if new.get("status") == "accepted" and now["state"] == "fixed" and now["way_id"]:
            con.execute("UPDATE report SET state='fixed' WHERE way_id=? AND kind=? AND state='open' AND seen_at<=? AND ABS(COALESCE(pos_m,0)-?)<80",
                        (now["way_id"], now["kind"], now["seen_at"], now["pos_m"] or 0))
        if r["media_id"] and new.get("status") == "accepted" and "lon" in new:
            keep = {k: new[k] for k in ("lon", "lat", "way_id", "pos_m", "unit_id", "precision")}
            keep.update(side=new.get("side") if new.get("side") in ("left", "right") else None, status="accepted", flag=None,
                        checked=sources.nepal_now(), method="checked by you", why="Placed by you", confidence=1.0)
            con.execute(f"UPDATE media SET {','.join(k + '=?' for k in keep)} WHERE id=?", (*keep.values(), r["media_id"]))
            con.execute("INSERT OR REPLACE INTO media_box VALUES(?,?,?,?,?)", (r["media_id"], new["lon"], new["lon"], new["lat"], new["lat"]))
        elif r["media_id"] and new.get("status") == "accepted":
            con.execute("UPDATE media SET status='accepted', flag=NULL, checked=? WHERE id=?", (sources.nepal_now(), r["media_id"]))
        return _touch(con)


def post_problem(con, body):
    at, now = _spot(con, body), sources.nepal_now()
    rid = agent.settle(con, dict(
        at, key=f"you:{now}:{at['lon']:.6f},{at['lat']:.6f}", side=one_of(body.get("side"), ("left", "right", "both", None), "side"),
        kind=one_of(body.get("kind"), tuple(problems.KINDS), "kind"), level=one_of(body.get("level", 2), (1, 2, 3), "level"), state="open",
        seen_at=now, confidence=1.0, status="accepted", note=" ".join(str(body.get("note") or "").split())[:240] or None, source="You"))
    return {"ok": True, "id": rid}


def post_watch(con, body):
    kind = "unit" if "unit" in body else "road"
    ref = whole(body.get(kind), kind)
    r = con.execute("SELECT name FROM area WHERE id=? AND level='unit'" if kind == "unit" else "SELECT COALESCE(name, ref) AS name FROM road WHERE id=?", (ref,)).fetchone()
    if r is None:
        raise Bad("No such place", 404)
    with db.WRITE, con:
        if body.get("on", True):
            con.execute("INSERT OR IGNORE INTO watch VALUES(?,?,?,?,?)", (f"{kind}:{ref}", kind, ref, r["name"], sources.nepal_now()))
        else:
            con.execute("DELETE FROM watch WHERE key=?", (f"{kind}:{ref}",))
    return {"ok": True}


def post_hashtag(con, body):
    tag = hashtags.clean(str(body.get("tag", "")))
    if len(tag) < 3:
        raise Bad("A hashtag needs at least 3 letters")
    if body.get("on", True):
        hashtags.add(con, tag)
    else:
        with db.WRITE, con:
            con.execute("UPDATE hashtag SET state='off', origin='you' WHERE tag=?", (tag.lower(),))
    return {"ok": True, "tag": tag}


def post_inbox(con, body):
    if not storage.folder():
        raise Bad("The storage folder isn't reachable. Set it up with: python3 run.py storage")
    if not _agent.acquire(blocking=False):
        raise Bad("The agent is already busy. Try again when it finishes.", 409)
    try:
        return agent.read_inbox(con, say=lambda m: print("inbox:", m, flush=True))
    finally:
        _agent.release()


def post_check(con, body):
    if not _agent.acquire(blocking=False):
        raise Bad("The agent is already searching. Try again when it finishes.", 409)
    try:
        return agent.watch_once(con, say=lambda m: print("watch:", m, flush=True))
    finally:
        _agent.release()


GET = [(r"/api/stats", api_stats), (r"/api/region", api_region), (r"/api/at", api_at), (r"/api/areas", api_areas),
       (r"/api/area/(\d+)", api_area), (r"/api/road/(\d+)", api_road), (r"/api/search", api_search),
       (r"/api/route", api_route), (r"/api/street", api_street), (r"/api/step", api_step), (r"/api/picture/(\d+)", api_picture), (r"/api/file/(\d+)", api_file),
       (r"/api/hashtags", api_hashtags),
       (r"/api/updates", api_updates), (r"/api/inspect", api_inspect), (r"/api/report/(\d+)", api_report), (r"/api/watch", api_watch), (r"/api/sources", api_sources)]
POST = [(r"/api/load", post_load), (r"/api/explore", post_explore), (r"/api/link", post_link), (r"/api/media/(\d+)", post_media),
        (r"/api/report/(\d+)", post_report), (r"/api/problem", post_problem), (r"/api/watch", post_watch), (r"/api/check", post_check),
        (r"/api/hashtag", post_hashtag), (r"/api/inbox", post_inbox)]


# ---- HTTP ----------------------------------------------------------------

class TileCache:
    def __init__(self, size=3000):
        self.size, self.data, self.lock = size, OrderedDict(), threading.Lock()

    def get(self, key, make):
        with self.lock:
            if key in self.data:
                self.data.move_to_end(key)
                return self.data[key]
        v = make()
        with self.lock:
            self.data[key] = v
            while len(self.data) > self.size:
                self.data.popitem(last=False)
        return v


tiles = TileCache()


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def send(self, code, body, ctype="application/json", cache="no-store"):
        if len(body) > 800 and "gzip" in self.headers.get("Accept-Encoding", "") and "woff" not in ctype:
            body, enc = gzip.compress(body, 5), True
        else:
            enc = False
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        self.send_header("X-Content-Type-Options", "nosniff")
        if enc:
            self.send_header("Content-Encoding", "gzip")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def send_file(self, path):
        """A file from the storage folder, in the pieces a video player asks for."""
        size = path.stat().st_size
        start, end = 0, size - 1
        m = re.fullmatch(r"bytes=(\d*)-(\d*)", self.headers.get("Range", ""))
        if m and (m[1] or m[2]):
            start = int(m[1]) if m[1] else max(0, size - int(m[2]))
            end = min(int(m[2]), size - 1) if m[1] and m[2] else size - 1
            if start > end:
                raise Bad("No such part", 416)
        self.send_response(206 if m else 200)
        self.send_header("Content-Type", mimetypes.guess_type(path.name)[0] or "application/octet-stream")
        self.send_header("Content-Length", str(end - start + 1))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "sandbox")
        self.send_header("Cache-Control", "private, max-age=3600")
        if m:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        with open(path, "rb") as f:
            f.seek(start)
            left = end - start + 1
            while left > 0 and (chunk := f.read(min(left, 1 << 18))):
                self.wfile.write(chunk)
                left -= len(chunk)

    def reply(self, obj, code=200):
        self.send(code, json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode())

    def local_only(self):
        """Refuse other websites that try to reach this server through the browser."""
        ok = {f"127.0.0.1:{self.server.server_port}", f"localhost:{self.server.server_port}"}
        origin = self.headers.get("Origin")
        if self.headers.get("Host") not in ok or (origin and urlsplit(origin).netloc not in ok):
            raise Bad("Not allowed", 403)

    def handle_safely(self, fn):
        try:
            self.local_only()
            fn()
        except Bad as e:
            self.reply({"error": str(e)}, e.code)
        except net.NetError as e:
            self.reply({"error": str(e)}, 502)
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True
        except Exception:
            traceback.print_exc()
            self.reply({"error": "Something went wrong. The details are in the terminal window."}, 500)

    def do_GET(self):
        self.handle_safely(self.get)

    def do_POST(self):
        self.handle_safely(self.post)

    def get(self):
        url = urlsplit(self.path)
        q = {k: v[0] for k, v in parse_qs(url.query).items()}
        m = re.fullmatch(r"/tiles/(base|media)/(\d{1,2})/(\d{1,7})/(\d{1,7})", url.path)
        if m:
            layer, (z, x, y) = m[1], map(int, m.groups()[1:])
            if z > 18 or x >= 1 << z or y >= 1 << z:
                raise Bad("No such tile", 404)
            con = db.connect()
            v = db.meta(con, "version" if layer == "base" else "media_version", 0)
            build = mvt.build if layer == "base" else mvt.build_media
            body = tiles.get((layer, v, z, x, y), lambda: build(con, z, x, y))
            return self.send(200, body, "application/vnd.mapbox-vector-tile", "public, max-age=86400")
        for pattern, fn in GET:
            m = re.fullmatch(pattern, url.path)
            if m:
                out = fn(db.connect(), q, *map(int, m.groups()))
                if isinstance(out, Redirect):
                    self.send_response(302)
                    self.send_header("Location", str(out))
                    self.send_header("Content-Length", "0")
                    self.send_header("Cache-Control", "private, max-age=600")
                    return self.end_headers()
                if isinstance(out, Path):
                    return self.send_file(out)
                return self.reply(out)
        self.static(url.path)

    def post(self):
        size = int(self.headers.get("Content-Length") or 0)
        if size > 20_000 or "application/json" not in self.headers.get("Content-Type", ""):
            raise Bad("Send a small JSON body")
        try:
            body = json.loads(self.rfile.read(size) or b"{}")
        except ValueError:
            raise Bad("That isn't valid JSON")
        if not isinstance(body, dict):
            raise Bad("Send a JSON object")
        path = urlsplit(self.path).path
        for pattern, fn in POST:
            m = re.fullmatch(pattern, path)
            if m:
                return self.reply(fn(db.connect(), body, *map(int, m.groups())))
        raise Bad("No such address", 404)

    def static(self, path):
        f = (WEB / (path.lstrip("/") or "index.html")).resolve()
        if WEB.resolve() not in f.parents or not f.is_file():
            raise Bad("Not found", 404)
        ctype = mimetypes.guess_type(f.name)[0] or "application/octet-stream"
        self.send(200, f.read_bytes(), ctype, "public, max-age=86400" if "vendor" in f.parts else "no-cache")


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = sys.platform != "win32"


def _watch_in_background():
    con = db.connect()
    agent.watch_forever(con, say=lambda m: print("watch:", m, flush=True), stop=threading.Event(), lock=_agent)


def serve(port=8770, ready=None, watch=True):
    for p in range(port, port + 20):
        try:
            httpd = Server(("127.0.0.1", p), Handler)
            break
        except OSError:
            continue
    else:
        sys.exit(f"Ports {port} to {port + 19} are all in use.")
    if ready:
        ready(httpd)
    if watch:
        threading.Thread(target=_watch_in_background, daemon=True).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        httpd.server_close()

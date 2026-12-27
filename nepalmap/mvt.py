"""Vector map tiles: only the roads, places and media inside one map square.

This is what keeps the map fast. The browser asks for the few squares on screen,
and each one carries just the detail that is visible at that zoom.
Format: Mapbox Vector Tile 2.1, written by hand so nothing needs installing.
"""
from __future__ import annotations

import json
import struct

from . import geo, roads, street

EXTENT = 4096
BUFFER = 96  # units drawn past the edge, so lines join up between tiles


# ---- Protocol-buffer encoding -------------------------------------------

def varint(n):
    out = bytearray()
    while n > 127:
        out.append(n & 127 | 128)
        n >>= 7
    out.append(n)
    return bytes(out)


def field(num, payload):
    return varint(num << 3 | 2) + varint(len(payload)) + payload


def zigzag(n):
    return n << 1 if n >= 0 else (-n << 1) - 1


def value(v):
    if isinstance(v, bool):
        return varint(7 << 3) + varint(int(v))
    if isinstance(v, int):
        return varint(6 << 3) + varint(zigzag(v))
    if isinstance(v, float):
        return varint(3 << 3 | 1) + struct.pack("<d", v)
    return field(1, str(v).encode("utf-8"))


class Layer:
    def __init__(self, name):
        self.name, self.keys, self.values, self.features = name, {}, {}, []

    def add(self, kind, parts, props, fid=None):
        """kind: 1 point, 2 line, 3 polygon. parts: lists of integer (x, y)."""
        geom, cx, cy = bytearray(), 0, 0
        for pts in parts:
            for start, count, cmd in ((0, 1, 1), (1, len(pts) - 1, 2)):
                if count < 1:
                    continue
                geom += varint(count << 3 | cmd)
                for x, y in pts[start:start + count]:
                    geom += varint(zigzag(x - cx)) + varint(zigzag(y - cy))
                    cx, cy = x, y
            if kind == 3:
                geom += varint(1 << 3 | 7)
        if not geom:
            return
        tags = b""
        for k, v in props.items():
            if v is None:
                continue
            tags += varint(self.keys.setdefault(k, len(self.keys)))
            tags += varint(self.values.setdefault((type(v), v), len(self.values)))
        head = varint(1 << 3) + varint(fid) if fid is not None and fid >= 0 else b""
        self.features.append(field(2, head + field(2, tags) + varint(3 << 3) + varint(kind) + field(4, bytes(geom))))

    def encode(self):
        if not self.features:
            return b""
        body = field(1, self.name.encode()) + b"".join(self.features)
        body += b"".join(field(3, k.encode()) for k in self.keys)
        body += b"".join(field(4, value(v)) for _, v in self.values)
        body += varint(5 << 3) + varint(EXTENT) + varint(15 << 3) + varint(2)
        return field(3, body)


# ---- Clipping ------------------------------------------------------------

LO, HI = -BUFFER, EXTENT + BUFFER


def clip_line(pts):
    """Cut a line to the tile square; it can come back in several pieces."""
    out, cur = [], []
    for (x1, y1), (x2, y2) in zip(pts, pts[1:]):
        t0, t1, dx, dy = 0.0, 1.0, x2 - x1, y2 - y1
        for p, q in ((-dx, x1 - LO), (dx, HI - x1), (-dy, y1 - LO), (dy, HI - y1)):
            if p == 0:
                if q < 0:
                    t0 = 2
                    break
            elif p < 0:
                t0 = max(t0, q / p)
            else:
                t1 = min(t1, q / p)
        if t0 > t1:
            if cur:
                out.append(cur)
                cur = []
            continue
        a, b = (x1 + t0 * dx, y1 + t0 * dy), (x1 + t1 * dx, y1 + t1 * dy)
        if not cur:
            cur = [a]
        cur.append(b)
        if t1 < 1:
            out.append(cur)
            cur = []
    if cur:
        out.append(cur)
    return out


def clip_ring(pts):
    for axis, edge, sign in ((0, LO, 1), (0, HI, -1), (1, LO, 1), (1, HI, -1)):
        out = []
        for a, b in zip(pts, pts[1:] + pts[:1]):
            ina, inb = (a[axis] - edge) * sign >= 0, (b[axis] - edge) * sign >= 0
            if ina:
                out.append(a)
            if ina != inb:
                t = (edge - a[axis]) / (b[axis] - a[axis])
                out.append((a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1])))
        pts = out
        if not pts:
            return []
    return pts


def ints(pts):
    out = []
    for x, y in pts:
        p = (round(x), round(y))
        if not out or out[-1] != p:
            out.append(p)
    return out


# ---- What shows at which zoom -------------------------------------------

def max_rank(z):
    for limit, rank in ((7, 0), (9, 1), (10, 2), (11, 3), (12, 4), (13, 5), (14, 6)):
        if z < limit:
            return rank
    return 7


PLACE_ZOOM = {"city": 6, "town": 9, "suburb": 11, "village": 11, "quarter": 12, "neighbourhood": 13,
              "hamlet": 13, "attraction": 13, "museum": 14, "viewpoint": 13, "historic": 15, "temple": 15}
UNIT_ZOOM = {"Metropolitan city": 5, "Sub-metropolitan city": 6, "Municipality": 8, "Rural municipality": 10}


def build(con, z, x, y):
    n = 1 << z
    w, s, e, nth = geo.tile_bounds(z, x, y, BUFFER / EXTENT)

    def project(lon, lat):
        wx, wy = geo.to_world(lon, lat)
        return (wx * n - x) * EXTENT, (wy * n - y) * EXTENT

    box = (w, e, s, nth)
    out = []

    # Municipality and district outlines
    area = Layer("areas")
    if z >= 5:
        level = "unit" if z >= 9 else "district"
        for r in con.execute(
                "SELECT a.id, a.name, a.type, a.geom FROM area_box b JOIN area a ON a.id=b.id "
                "WHERE b.x1>=? AND b.x0<=? AND b.y1>=? AND b.y0<=? AND a.level=?", (*box, level)):
            for rings in roads.areas(con).poly.get(r["id"]) or _polys(r["geom"]):
                parts = []
                for ring in rings:
                    c = ints(clip_ring(geo.simplify([project(*p) for p in ring[:-1]], 6)))
                    if len(c) > 2:
                        parts.append(c)
                if parts:
                    area.add(3, parts, {"id": r["id"], "name": r["name"], "type": r["type"]}, r["id"])
    out.append(area)

    # Roads
    line = Layer("roads")
    rank = max_rank(z)
    have = {r[0] for r in con.execute("SELECT cell FROM loaded")} if z >= 12 else ()
    detail = any(f"{i},{j}" in have for i, j in roads.cells_for(*geo.tile_bounds(z, x, y))) if have else False
    for r in con.execute(
            "SELECT w.id, w.rank, w.class, w.name, w.ref, w.oneway, w.road_id, w.src, w.state, w.geom "
            "FROM way_box b JOIN way w ON w.id=b.id "
            "WHERE b.x1>=? AND b.x0<=? AND b.y1>=? AND b.y0<=? AND b.r0<=? ORDER BY w.rank DESC", (*box, rank)):
        if detail and r["src"] == "starter":
            continue  # approximate highways give way to real ones up close
        pts = [project(*p) for p in geo.unpack(r["geom"])]
        if z < 16:
            pts = geo.simplify(pts, 8 if z < 12 else 4)
        parts = [p for p in (ints(c) for c in clip_line(pts)) if len(p) > 1]
        if not parts:
            continue
        if z < 11 and sum(abs(p[0][0] - p[-1][0]) + abs(p[0][1] - p[-1][1]) for p in parts) < 6:
            continue  # smaller than a pixel
        props = {"wid": r["id"], "rank": r["rank"]}
        if r["src"] == "starter":
            props["approx"] = 1
        if z >= 9:
            props.update(name=r["name"], ref=r["ref"], road=r["road_id"])
        if z >= 13:
            props.update(cls=r["class"], oneway=r["oneway"] or None)
        if r["state"]:
            props["building"] = 1
        line.add(2, parts, props)
    out.append(line)

    # Towns, villages and landmarks. Municipalities are labelled here too.
    dot = Layer("places")
    kinds = [t for t, mz in UNIT_ZOOM.items() if z >= mz]
    if kinds:
        for r in con.execute(
                "SELECT id, name, type, lon, lat FROM area WHERE level='unit' AND lon BETWEEN ? AND ? "
                f"AND lat BETWEEN ? AND ? AND type IN ({','.join('?' * len(kinds))})", (*box, *kinds)):
            dot.add(1, [ints([project(r["lon"], r["lat"])])],
                    {"unit": r["id"], "name": r["name"], "kind": "unit",
                     "ord": 4 if r["name"] == "Kathmandu" else UNIT_ZOOM[r["type"]]})  # the capital always shows
    kinds = [k for k, mz in PLACE_ZOOM.items() if z >= mz]
    if kinds:
        for r in con.execute(
                "SELECT p.* FROM place_box b JOIN place p ON p.id=b.id WHERE b.x1>=? AND b.x0<=? "
                f"AND b.y1>=? AND b.y0<=? AND p.kind IN ({','.join('?' * len(kinds))}) "
                "ORDER BY importance DESC LIMIT 400", (*box, *kinds)):
            dot.add(1, [ints([project(r["lon"], r["lat"])])],
                    {"pid": r["id"], "name": r["name"], "kind": r["kind"], "ord": PLACE_ZOOM[r["kind"]]})
    out.append(dot)

    return b"".join(l.encode() for l in out)


def build_media(con, z, x, y):
    """Photos and videos, gathered into one bubble per small square so nothing piles up."""
    n = 1 << z
    w, s, e, nth = geo.tile_bounds(z, x, y)
    bubble, size = {}, 96 if z >= 16 else 384
    for r in con.execute(
            "SELECT m.id, m.kind, m.lon, m.lat FROM media_box b JOIN media m ON m.id=b.id "
            "WHERE b.x1>=? AND b.x0<=? AND b.y1>=? AND b.y0<=? AND m.status IN ('auto','accepted')"
            + (" AND m.heading IS NULL" if z >= 14 else ""), (w, e, s, nth)):  # up close, coloured street edges show these
        wx, wy = geo.to_world(r["lon"], r["lat"])
        px, py = (wx * n - x) * EXTENT, (wy * n - y) * EXTENT
        if not (0 <= px < EXTENT and 0 <= py < EXTENT):
            continue  # belongs to the neighbouring tile
        b = bubble.setdefault((int(px / size), int(py / size)), [0, 0.0, 0.0, r["id"]])
        b[0] += 1
        b[1] += px
        b[2] += py
    media = Layer("media")
    for c, sx, sy, mid in bubble.values():
        media.add(1, [ints([(sx / c, sy / c)])], {"n": c, "mid": mid})
    return media.encode() + _state(con, z, x, y)


def _state(con, z, x, y):
    """The state of the streets: problems, and which sides have been seen and how recently."""
    n = 1 << z
    w, s, e, nth = geo.tile_bounds(z, x, y, BUFFER / EXTENT)

    def project(p):
        wx, wy = geo.to_world(*p)
        return (wx * n - x) * EXTENT, (wy * n - y) * EXTENT

    def stretch(layer, geom, a, b, props):
        for part in clip_line([project(p) for p in street.cut(geo.unpack(geom), a, b)]):
            part = ints(part)
            if len(part) > 1:
                layer.add(2, [part], props)

    dots, bad, seen = Layer("problems"), Layer("bad"), Layer("seen")
    for r in con.execute(
            "SELECT r.*, w.geom, w.rank FROM report_box b JOIN report r ON r.id=b.id LEFT JOIN way w ON w.id=r.way_id WHERE b.x1>=? AND b.x0<=? "
            "AND b.y1>=? AND b.y0<=? AND r.state='open' AND r.status IN ('auto','accepted') ORDER BY r.level DESC", (w, e, s, nth)):
        px, py = project((r["lon"], r["lat"]))
        props = {"rid": r["id"], "kind": r["kind"], "level": r["level"], "rough": 0 if r["precision"] == "spot" else 1}
        if 0 <= px < EXTENT and 0 <= py < EXTENT:
            dots.add(1, [ints([(px, py)])], props)
        if z >= 12 and r["geom"] and r["pos_m"] is not None:
            half = 25 if r["precision"] == "spot" else 150
            for side in ("left", "right") if r["side"] in (None, "both") else (r["side"],):
                stretch(bad, r["geom"], r["pos_m"] - half, r["pos_m"] + half, dict(props, side=side, rank=r["rank"]))
    if z >= 14:
        for r in con.execute(
                "SELECT m.pos_m, m.side, m.seen_at, w.geom, w.rank FROM media_box b JOIN media m ON m.id=b.id JOIN way w ON w.id=m.way_id "
                "WHERE b.x1>=? AND b.x0<=? AND b.y1>=? AND b.y0<=? AND m.precision='spot' AND m.pos_m IS NOT NULL "
                "AND m.kind<>'article' AND m.status IN ('auto','accepted') ORDER BY m.seen_at LIMIT 3000", (w, e, s, nth)):
            age = street.age_days(r["seen_at"])
            stretch(seen, r["geom"], r["pos_m"] - 10, r["pos_m"] + 10,
                    {"side": r["side"] or "middle", "rank": r["rank"], "age": 3 if age is None else 0 if age < 180 else 1 if age < 730 else 2})
    return seen.encode() + bad.encode() + dots.encode()


def _polys(geom):
    g = json.loads(geom)
    return g["coordinates"] if g["type"] == "MultiPolygon" else [g["coordinates"]]

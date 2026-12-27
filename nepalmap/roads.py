"""Builds the road network: turns raw road lines into ways, junctions and edges.

Two ways in, same result:
  * load_region()  fetches one small area from OpenStreetMap when someone looks at it
  * osm_import.py  loads the whole country from one downloaded file
"""
from __future__ import annotations

import gzip
import json
import math
import threading
import time
from collections import Counter

from . import db, geo, hashtags, net

STARTER = db.ROOT / "data" / "starter"
CELL = 0.02  # degrees; about 2 x 2.2 km. The unit of on-demand loading.
REFRESH_DAYS = 14  # streets you look at again after this long are fetched again
MAX_WIDE, MAX_TALL = 5, 4  # cells per request; the middle of a bigger area is loaded first
OVERPASS = [
    "https://overpass-api.de/api/interpreter",
    "https://overpass.private.coffee/api/interpreter",
]
PLACE_WEIGHT = {
    "city": 1.0, "town": 0.8, "suburb": 0.6, "village": 0.5, "neighbourhood": 0.45,
    "quarter": 0.45, "hamlet": 0.3, "attraction": 0.6, "viewpoint": 0.5,
    "museum": 0.5, "historic": 0.5, "temple": 0.4,
}


# ---- Which municipality is a point in? ----------------------------------

class Areas:
    """All municipality outlines in memory, with a coarse grid for quick lookup."""

    GRID = 0.1

    def __init__(self, con):
        self.poly, self.info, self.grid = {}, {}, {}
        for r in con.execute("SELECT * FROM area"):
            self.info[r["id"]] = dict(r, geom=None)
            if r["level"] != "unit":
                continue
            g = json.loads(r["geom"])
            polys = g["coordinates"] if g["type"] == "MultiPolygon" else [g["coordinates"]]
            self.poly[r["id"]] = polys
            for p in polys:
                x0, y0, x1, y1 = geo.bbox(p[0])
                for i in range(int(x0 / self.GRID), int(x1 / self.GRID) + 1):
                    for j in range(int(y0 / self.GRID), int(y1 / self.GRID) + 1):
                        cell = self.grid.setdefault((i, j), [])
                        if r["id"] not in cell:
                            cell.append(r["id"])

    def unit_at(self, lon, lat):
        for i in self.grid.get((int(lon / self.GRID), int(lat / self.GRID)), ()):
            if geo.in_polygons(lon, lat, self.poly[i]):
                return i
        return None

    def chain(self, unit_id):
        """[unit, district, province] rows for a unit."""
        out, i = [], unit_id
        while i:
            row = self.info.get(i)
            if not row:
                break
            out.append(row)
            i = row["parent"]
        return out


_areas = {}
_areas_lock = threading.Lock()


def areas(con) -> Areas:
    path = con.execute("PRAGMA database_list").fetchone()[2]
    with _areas_lock:
        if path not in _areas:
            _areas[path] = Areas(con)
        return _areas[path]


# ---- Raw ways to network -------------------------------------------------

def road_class(tags):
    """OpenStreetMap highway value to one of ours, or None if it isn't a road or path."""
    c = tags.get("highway", "")
    if c == "construction":  # a road being built: treat it as what it will become
        c = tags.get("construction", "")
        c = "unclassified" if c in ("", "yes") else c
    c = c[:-5] if c.endswith("_link") else c
    return c if c in db.RANK and tags.get("area") != "yes" else None


def norm(s):
    return " ".join((s or "").lower().split())


def sidewalk(tags):
    """'both', 'left', 'right', 'none', or None when nobody has mapped it."""
    left = tags.get("sidewalk:left") or tags.get("sidewalk:both")
    right = tags.get("sidewalk:right") or tags.get("sidewalk:both")
    if left or right:
        have = [n for n, v in (("left", left), ("right", right)) if v and v != "no"]
        return {0: "none", 2: "both"}.get(len(have), have[0] if have else None)
    v = tags.get("sidewalk")
    return "none" if v == "no" else v if v in ("both", "left", "right", "none") else None


def way_row(way_id, tags, coords, src, index):
    """Columns for one way, or None when it lies outside Nepal."""
    cls = road_class(tags)
    if cls is None or len(coords) < 2:
        return None
    unit = index.unit_at(*coords[len(coords) // 2]) or index.unit_at(*coords[0]) or index.unit_at(*coords[-1])
    if unit is None:
        return None
    ow = tags.get("oneway")
    oneway = 1 if ow in ("yes", "1", "true") or tags.get("junction") == "roundabout" else -1 if ow == "-1" else 0
    name = tags.get("name:en") or tags.get("name")
    name_ne = tags.get("name:ne") or (tags.get("name") if tags.get("name") != name else None)
    ref = (tags.get("ref") or "").split(";")[0].strip() or None
    return dict(id=way_id, cls=cls, rank=db.RANK[cls], name=name, name_ne=name_ne, ref=ref,
                surface=tags.get("surface"), oneway=oneway, unit=unit,
                state="construction" if tags.get("highway") == "construction" else None,
                lanes=tags.get("lanes"), width=tags.get("width"), smoothness=tags.get("smoothness"),
                sidewalk=sidewalk(tags), lit=tags.get("lit"), bridge=int(tags.get("bridge", "no") != "no"),
                length=geo.length_m(coords), coords=coords, src=src)


def road_key(w):
    """What makes two pieces the same road: the highway number, or the name within one municipality."""
    if w["ref"]:
        return "ref:" + w["ref"].upper().replace(" ", "")
    if w["name"]:
        return f"name:{norm(w['name'])}@{w['unit']}"
    return None


class Writer:
    """Writes ways in batches and keeps the road groups up to date."""

    def __init__(self, con):
        self.con, self.roads, self.touched = con, {}, set()

    def road_id(self, w):
        key = road_key(w)
        if key is None:
            return None
        rid = self.roads.get(key)
        if rid is None:
            row = self.con.execute("SELECT id FROM road WHERE key=?", (key,)).fetchone()
            rid = row[0] if row else self.con.execute(
                "INSERT INTO road(key, ref, rank) VALUES(?,?,?)", (key, w["ref"], w["rank"])).lastrowid
            self.roads[key] = rid
        self.touched.add(rid)
        return rid

    def write(self, batch):
        """batch: list of (way dict, node ids, sorted split positions)."""
        con = self.con
        ways, boxes, nodes, edges = [], [], {}, []
        for w, ids, cuts in batch:
            x0, y0, x1, y1 = geo.bbox(w["coords"])
            ways.append((w["id"], w["cls"], w["rank"], w["name"], w["name_ne"], w["ref"], w["surface"],
                         w["oneway"], self.road_id(w), w["unit"], w["length"], geo.pack(w["coords"]), w["src"],
                         w["state"], w["lanes"], w["width"], w["smoothness"], w["sidewalk"], w["lit"], w["bridge"]))
            boxes.append((w["id"], x0, x1, y0, y1, w["rank"], w["rank"]))
            for a, b in zip(cuts, cuts[1:]):
                nodes[ids[a]], nodes[ids[b]] = w["coords"][a], w["coords"][b]
                edges.append((w["id"], ids[a], ids[b], a, b, w["rank"], w["oneway"],
                              geo.length_m(w["coords"][a:b + 1])))
        con.executemany("INSERT OR REPLACE INTO way(id,class,rank,name,name_ne,ref,surface,oneway,road_id,unit_id,length_m,geom,src,"
                        "state,lanes,width,smoothness,sidewalk,lit,bridge) VALUES(" + ",".join("?" * 20) + ")", ways)
        con.executemany("INSERT OR REPLACE INTO way_box VALUES(?,?,?,?,?,?,?)", boxes)
        con.executemany("INSERT OR IGNORE INTO node VALUES(?,?,?)", ((i, x, y) for i, (x, y) in nodes.items()))
        con.executemany("INSERT INTO edge(way_id,u,v,i0,i1,rank,oneway,length_m) VALUES(?,?,?,?,?,?,?,?)", edges)

    def finish(self):
        """Refresh totals and pick the most-used name for each road that changed."""
        for rid in self.touched:
            rows = self.con.execute(
                "SELECT name, name_ne, rank, length_m FROM way WHERE road_id=?", (rid,)).fetchall()
            names, names_ne = Counter(), Counter()
            for r in rows:
                if r["name"]:
                    names[r["name"]] += r["length_m"]
                if r["name_ne"]:
                    names_ne[r["name_ne"]] += r["length_m"]
            self.con.execute(
                "UPDATE road SET name=?, name_ne=?, rank=?, length_m=? WHERE id=?",
                (names.most_common(1)[0][0] if names else None,
                 names_ne.most_common(1)[0][0] if names_ne else None,
                 min((r["rank"] for r in rows), default=9), sum(r["length_m"] for r in rows), rid))
        self.touched.clear()


def cut_points(ids, junctions, extra=()):
    """Positions where a way is split: both ends, and every shared node."""
    last = len(ids) - 1
    return [i for i, n in enumerate(ids) if i in (0, last) or n in junctions or n in extra]


def write_places(con, places, src):
    """places: (id, kind, name, name_ne, lon, lat)."""
    index = areas(con)
    for pid, kind, name, name_ne, lon, lat in places:
        unit = index.unit_at(lon, lat)
        if unit is None:
            continue
        con.execute("INSERT OR REPLACE INTO place VALUES(?,?,?,?,?,?,?,?,?)",
                    (pid, kind, name, name_ne, lon, lat, unit, PLACE_WEIGHT.get(kind, 0.3), src))
        con.execute("INSERT OR REPLACE INTO place_box VALUES(?,?,?,?,?)", (pid, lon, lon, lat, lat))


def place_from_tags(kind_id, osm_id, tags, lon, lat):
    """An OpenStreetMap object to a place row. kind_id: 0 node, 1 way, 2 relation."""
    name = tags.get("name:en") or tags.get("name")
    if not name:
        return None
    if tags.get("place") in PLACE_WEIGHT:
        kind = tags["place"]
    elif tags.get("tourism") in ("attraction", "viewpoint", "museum"):
        kind = tags["tourism"]
    elif tags.get("historic"):
        kind = "historic"
    elif tags.get("amenity") == "place_of_worship":
        kind = "temple"
    else:
        return None
    name_ne = tags.get("name:ne") or (tags.get("name") if tags.get("name") != name else None)
    return osm_id * 4 + kind_id, kind, name, name_ne, lon, lat


# ---- Starter data --------------------------------------------------------

def _starter(name):
    with gzip.open(STARTER / f"{name}.json.gz", "rt", encoding="utf-8") as f:
        return json.load(f)


def seed(con):
    """Fill an empty database: boundaries, municipalities and approximate main highways."""
    hashtags.seed(con)
    if db.meta(con, "seeded"):
        return False
    with db.WRITE, con:
        districts = _starter("districts")
        provinces = {p: 9001 + i for i, p in enumerate(sorted({d["province"] for d in districts}))}
        rows = [(i, "province", "Province", p, None, None, None, None, None) for p, i in provinces.items()]
        rows += [(8000 + d["id"], "district", "District", d["name"], None, provinces[d["province"]],
                  *d["pt"], json.dumps(d["geometry"])) for d in districts]
        units = _starter("units")
        rows += [(u["id"], "unit", u["type"], u["name"], None, 8000 + u["district"],
                  *u["pt"], json.dumps(u["geometry"])) for u in units]
        con.executemany("INSERT INTO area VALUES(?,?,?,?,?,?,?,?,?)", rows)
        for i, g in [(u["id"], u["geometry"]) for u in units] + [(8000 + d["id"], d["geometry"]) for d in districts]:
            polys = g["coordinates"] if g["type"] == "MultiPolygon" else [g["coordinates"]]
            x0, y0, x1, y1 = geo.bbox([c for p in polys for c in p[0]])
            con.execute("INSERT INTO area_box VALUES(?,?,?,?,?)", (i, x0, x1, y0, y1))
        write_places(con, [(-i - 1, "town", p["name"], None, *p["pt"])
                           for i, p in enumerate(_starter("places"))], "geonames")

        # The starter highways have no junction ids, so shared coordinates stand in for them.
        lines = [[tuple(c) for c in r["geometry"]] for r in _starter("roads")]
        ids, use = {}, Counter()
        for line in lines:
            for c in line:
                ids.setdefault(c, -len(ids) - 1)
            use.update(set(line))
        junctions = {ids[c] for c, n in use.items() if n > 1}
        index, batch = areas(con), []
        for i, line in enumerate(lines):
            w = way_row(-i - 1, {"highway": "trunk"}, line, "starter", index)
            if w:
                node_ids = [ids[c] for c in line]
                batch.append((w, node_ids, cut_points(node_ids, junctions)))
        writer = Writer(con)
        writer.write(batch)
        writer.finish()
        db.set_meta(con, "seeded", "1")
        db.set_meta(con, "roads", "starter")
        db.bump(con)
    return True


# ---- On demand: load only the area being looked at -----------------------

def cells_for(west, south, east, north):
    return [(i, j)
            for i in range(math.floor(west / CELL), math.floor(east / CELL) + 1)
            for j in range(math.floor(south / CELL), math.floor(north / CELL) + 1)]


def missing_cells(con, box):
    """Squares whose streets aren't stored, or were stored too long ago."""
    old = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(time.time() - REFRESH_DAYS * 86400))
    if db.meta(con, "roads") == "full" and (db.meta(con, "roads_date") or "") > old[:10]:
        return []
    have = {r[0] for r in con.execute("SELECT cell FROM loaded WHERE at > ?", (old,))}
    index = areas(con)
    out = []
    for i, j in cells_for(*box):
        if f"{i},{j}" in have:
            continue
        # Skip cells that lie entirely outside Nepal.
        pts = [((i + a / 2) * CELL, (j + b / 2) * CELL) for a in range(3) for b in range(3)]
        if any(index.unit_at(*p) for p in pts):
            out.append((i, j))
    return out


def share_loaded(con, unit_id, box):
    """How much of a municipality has its streets stored, from 0 to 1."""
    if db.meta(con, "roads") == "full":
        return 1.0
    index = areas(con)
    cells = [c for c in cells_for(*box) if index.unit_at((c[0] + 0.5) * CELL, (c[1] + 0.5) * CELL) == unit_id]
    have = {r[0] for r in con.execute("SELECT cell FROM loaded")}
    return sum(f"{i},{j}" in have for i, j in cells) / max(1, len(cells))


def overpass_query(s, w, n, e):
    b = f"({s:.5f},{w:.5f},{n:.5f},{e:.5f})"
    return (f"[out:json][timeout:60];way[highway]{b};out body geom qt;"
            f"(node[place][name]{b};nwr[tourism~\"^(attraction|viewpoint|museum)$\"][name]{b};"
            f"nwr[historic][name]{b};nwr[amenity=place_of_worship][name]{b};);out center qt;")


_loading = threading.Lock()


def load_region(con, west, south, east, north):
    """Make sure the roads in this box are stored. Returns what was added."""
    cx, cy = (west + east) / 2, (south + north) / 2
    w, h = min(east - west, (MAX_WIDE - 1) * CELL), min(north - south, (MAX_TALL - 1) * CELL)
    partial = w < east - west or h < north - south
    box = (cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2)
    if not missing_cells(con, box):
        return {"loaded": 0, "ways": 0, "partial": partial}
    with _loading:  # one request to the public server at a time
        cells = missing_cells(con, box)
        if not cells:
            return {"loaded": 0, "ways": 0}
        i0, i1 = min(c[0] for c in cells), max(c[0] for c in cells) + 1
        j0, j1 = min(c[1] for c in cells), max(c[1] for c in cells) + 1
        q = overpass_query(j0 * CELL, i0 * CELL, j1 * CELL, i1 * CELL)
        data, error = None, None
        for url in OVERPASS:
            try:
                data = net.get_json(url, form={"data": q}, timeout=75)
                break
            except net.NetError as e:
                error = e
        if data is None:
            raise error
        if "runtime error" in data.get("remark", ""):
            raise net.NetError("The OpenStreetMap server ran out of time for this area. Zoom in and try again.")
        box_cells = [(i, j) for i in range(i0, i1) for j in range(j0, j1)]
        n = store_overpass(con, data, box_cells)
    return {"loaded": len(box_cells), "ways": n, "partial": partial}


def store_overpass(con, data, cells):
    raw, places = [], []
    for el in data.get("elements", []):
        tags = el.get("tags") or {}
        if el["type"] == "way" and "geometry" in el and "nodes" in el:
            pts = [(n, (g["lon"], g["lat"])) for n, g in zip(el["nodes"], el["geometry"]) if g]
            if len(pts) > 1:
                raw.append((el["id"], tags, [p[0] for p in pts], [p[1] for p in pts]))
        else:
            at = el if "lat" in el else el.get("center")
            if at:
                p = place_from_tags({"node": 0, "way": 1, "relation": 2}[el["type"]], el["id"], tags, at["lon"], at["lat"])
                if p:
                    places.append(p)
    index = areas(con)
    kept = [(way_row(i, t, c, "osm", index), n) for i, t, n, c in raw]
    kept = [(w, n) for w, n in kept if w]
    use = Counter(n for _, ids in kept for n in set(ids))
    junctions = {n for n, k in use.items() if k > 1}
    with db.WRITE, con:
        writer, batch = Writer(con), []
        for w, ids in kept:
            # A road that crosses into an area loaded earlier keeps the junctions found there.
            old = {r[k] for r in con.execute("SELECT u, v FROM edge WHERE way_id=?", (w["id"],)) for k in (0, 1)}
            if old:
                con.execute("DELETE FROM edge WHERE way_id=?", (w["id"],))
            batch.append((w, ids, cut_points(ids, junctions, old)))
        writer.write(batch)
        writer.finish()
        write_places(con, places, "osm")
        now = time.strftime("%Y-%m-%dT%H:%M:%S")
        con.executemany("INSERT OR REPLACE INTO loaded VALUES(?,?)", ((f"{i},{j}", now) for i, j in cells))
        if db.meta(con, "roads") == "starter":
            db.set_meta(con, "roads", "partial")
        db.bump(con)
    return len(kept)

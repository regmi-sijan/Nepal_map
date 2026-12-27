"""Loads every mapped road in Nepal from one OpenStreetMap file.

Needs two packages (osmium, numpy); `python3 run.py full` installs them into a
private .venv folder, so nothing else on the computer changes.
"""
from __future__ import annotations

import shutil
import sys
import time
import urllib.request
from pathlib import Path

from . import db, net, roads

URLS = [
    "https://download.geofabrik.de/asia/nepal-latest.osm.pbf",
    "https://download.geofabrik.de/asia/nepal/nepal-latest.osm.pbf",
]
PBF = db.ROOT / "data" / "nepal-latest.osm.pbf"
NEED_GB = 4


def download(dest=PBF):
    dest.parent.mkdir(parents=True, exist_ok=True)
    free = shutil.disk_usage(db.ROOT).free / 1e9
    if free < NEED_GB:
        sys.exit(f"Only {free:.1f} GB free on this disk. The full map needs about {NEED_GB} GB while importing.")
    part = dest.with_suffix(".part")
    for url in URLS:
        req = urllib.request.Request(url, headers={"User-Agent": net.USER_AGENT})
        try:
            with urllib.request.urlopen(req, timeout=60, context=net._context()) as r, open(part, "wb") as f:
                total, got, shown = int(r.headers.get("Content-Length", 0)), 0, 0
                print(f"Downloading {total / 1e6:.0f} MB from {url}")
                while chunk := r.read(1 << 20):
                    f.write(chunk)
                    got += len(chunk)
                    if total and got * 20 // total > shown:
                        shown = got * 20 // total
                        print(f"  {shown * 5}%", flush=True)
            if total and got != total:
                raise OSError("the download stopped early")
            part.replace(dest)
            return dest
        except OSError as e:
            print(f"  {url}: {e}")
    sys.exit(f"Couldn't download the map. You can fetch {URLS[0]} in a browser, "
             f"put it in {dest.parent}, and run this again.")


def run(con, path=PBF):
    import numpy as np
    import osmium
    from osmium.filter import KeyFilter

    path, t0 = str(path), time.time()

    def log(msg):
        print(f"[{time.time() - t0:5.0f}s] {msg}", flush=True)

    log("Pass 1 of 2: finding junctions")
    chunks, buf = [], []
    for w in osmium.FileProcessor(path, osmium.osm.WAY).with_filter(KeyFilter("highway")):
        if roads.road_class(w.tags):
            buf.extend({n.ref for n in w.nodes})
            if len(buf) > 2_000_000:
                chunks.append(np.array(buf, dtype=np.int64))
                buf = []
    chunks.append(np.array(buf, dtype=np.int64))
    refs = np.concatenate(chunks)
    refs.sort()
    junctions = set(np.unique(refs[1:][refs[1:] == refs[:-1]]).tolist())
    log(f"{len(junctions):,} junctions")
    del refs, chunks, buf

    log("Pass 2 of 2: storing roads and places")
    index = roads.areas(con)
    with db.WRITE, con:
        for t in ("way", "way_box", "edge", "node", "road", "loaded"):
            con.execute(f"DELETE FROM {t}")
        con.execute("DELETE FROM place_box WHERE id IN (SELECT id FROM place WHERE src='osm')")
        con.execute("DELETE FROM place WHERE src='osm'")
        writer, batch, places, n = roads.Writer(con), [], [], 0
        fp = (osmium.FileProcessor(path, osmium.osm.NODE | osmium.osm.WAY).with_locations()
              .with_filter(KeyFilter("highway", "place", "tourism", "historic", "amenity")))
        for o in fp:
            if o.is_node():
                p = roads.place_from_tags(0, o.id, o.tags, o.location.lon, o.location.lat)
                if p:
                    places.append(p)
                continue
            pts = [(nd.ref, (nd.lon, nd.lat)) for nd in o.nodes if nd.location.valid()]
            if len(pts) < 2:
                continue
            if roads.road_class(o.tags):
                w = roads.way_row(o.id, o.tags, [p[1] for p in pts], "osm", index)
                if w:
                    ids = [p[0] for p in pts]
                    batch.append((w, ids, roads.cut_points(ids, junctions)))
                    if len(batch) >= 5000:
                        writer.write(batch)
                        n += len(batch)
                        batch = []
                        if n % 100_000 == 0:
                            log(f"{n:,} road pieces")
            else:
                mid = pts[len(pts) // 2][1]
                p = roads.place_from_tags(1, o.id, o.tags, *mid)
                if p:
                    places.append(p)
        writer.write(batch)
        n += len(batch)
        log(f"{n:,} road pieces, {len(places):,} places. Grouping roads by name")
        writer.finish()
        roads.write_places(con, places, "osm")
        db.set_meta(con, "roads", "full")
        db.set_meta(con, "roads_date", time.strftime("%Y-%m-%d", time.localtime(Path(path).stat().st_mtime)))
        db.bump(con)
    con.execute("ANALYZE")
    log("Done")
    return n

"""Storage: one SQLite file with spatial (R-tree) indexes.

way    full road geometry, stored once
edge   a stretch of a way between two junctions: the routable network
node   junctions and road ends
road   ways grouped under one name or highway number, "road by road"
area   provinces, districts and municipalities
place  towns, villages and landmarks: the names the matcher knows
media  photos, videos, articles and links found by the agent
report what is wrong with a street, on which side, since when, and whether it is still so
"""
from __future__ import annotations

import os
import sqlite3
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DB_PATH = Path(os.environ.get("NEPAL_DB", ROOT / "data" / "nepal.db"))

# Road classes from most to least important. The number is the rank used
# everywhere: which zoom a road appears at, and which roads routing prefers.
RANK = {
    "motorway": 0, "trunk": 0, "primary": 1, "secondary": 2, "tertiary": 3,
    "unclassified": 4, "residential": 5, "living_street": 5, "road": 5,
    "service": 6, "track": 6, "pedestrian": 6,
    "path": 7, "footway": 7, "steps": 7, "cycleway": 7, "bridleway": 7,
}
DRIVABLE_MAX = 6
SPEED = {0: 45, 1: 40, 2: 32, 3: 27, 4: 20, 5: 18, 6: 12, 7: 4}  # km/h, rough averages

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS area(
  id INTEGER PRIMARY KEY, level TEXT, type TEXT, name TEXT, name_ne TEXT,
  parent INTEGER, lon REAL, lat REAL, geom TEXT);
CREATE INDEX IF NOT EXISTS area_parent ON area(parent, level);
CREATE VIRTUAL TABLE IF NOT EXISTS area_box USING rtree(id, x0, x1, y0, y1);
CREATE TABLE IF NOT EXISTS road(
  id INTEGER PRIMARY KEY, key TEXT UNIQUE, name TEXT, name_ne TEXT, ref TEXT,
  rank INTEGER, length_m REAL DEFAULT 0);
CREATE TABLE IF NOT EXISTS way(
  id INTEGER PRIMARY KEY, class TEXT, rank INTEGER, name TEXT, name_ne TEXT, ref TEXT,
  surface TEXT, oneway INTEGER, road_id INTEGER, unit_id INTEGER,
  length_m REAL, geom BLOB, src TEXT);
CREATE INDEX IF NOT EXISTS way_road ON way(road_id);
CREATE INDEX IF NOT EXISTS way_unit ON way(unit_id, road_id);
CREATE VIRTUAL TABLE IF NOT EXISTS way_box USING rtree(id, x0, x1, y0, y1, r0, r1);
CREATE TABLE IF NOT EXISTS node(id INTEGER PRIMARY KEY, lon REAL, lat REAL);
CREATE TABLE IF NOT EXISTS edge(
  id INTEGER PRIMARY KEY, way_id INTEGER, u INTEGER, v INTEGER,
  i0 INTEGER, i1 INTEGER, rank INTEGER, oneway INTEGER, length_m REAL);
CREATE INDEX IF NOT EXISTS edge_u ON edge(u);
CREATE INDEX IF NOT EXISTS edge_v ON edge(v);
CREATE INDEX IF NOT EXISTS edge_way ON edge(way_id);
CREATE TABLE IF NOT EXISTS place(
  id INTEGER PRIMARY KEY, kind TEXT, name TEXT, name_ne TEXT,
  lon REAL, lat REAL, unit_id INTEGER, importance REAL, src TEXT);
CREATE VIRTUAL TABLE IF NOT EXISTS place_box USING rtree(id, x0, x1, y0, y1);
CREATE TABLE IF NOT EXISTS loaded(cell TEXT PRIMARY KEY, at TEXT);
CREATE TABLE IF NOT EXISTS media(
  id INTEGER PRIMARY KEY, source TEXT, source_id TEXT, kind TEXT,
  title TEXT, descr TEXT, url TEXT, thumb TEXT, author TEXT,
  license TEXT, license_url TEXT, taken_at TEXT,
  item_lon REAL, item_lat REAL,             -- where the source says it is, if it says
  lon REAL, lat REAL,                       -- where we put it
  place_id INTEGER, way_id INTEGER, unit_id INTEGER,
  confidence REAL, method TEXT, status TEXT, why TEXT, found_at TEXT,
  UNIQUE(source, source_id));
CREATE INDEX IF NOT EXISTS media_unit ON media(unit_id, status);
CREATE INDEX IF NOT EXISTS media_way ON media(way_id);
CREATE VIRTUAL TABLE IF NOT EXISTS media_box USING rtree(id, x0, x1, y0, y1);
CREATE TABLE IF NOT EXISTS visit(
  target TEXT PRIMARY KEY, at TEXT, found INTEGER, note TEXT);
CREATE TABLE IF NOT EXISTS report(
  id INTEGER PRIMARY KEY, key TEXT UNIQUE, media_id INTEGER,
  kind TEXT, level INTEGER,                 -- 1 minor, 2 bad, 3 not passable
  state TEXT,                               -- open, fixed, replaced (by a newer report)
  way_id INTEGER, pos_m REAL, side TEXT,    -- side: left/right of the drawn direction, or both
  unit_id INTEGER, lon REAL, lat REAL,
  precision TEXT,                           -- spot, stretch (right road, spot unknown), area
  seen_at TEXT, found_at TEXT, confidence REAL,
  status TEXT, flag TEXT,                   -- flag: why a person should look, empty when sure
  options TEXT, note TEXT, source TEXT, url TEXT);
CREATE INDEX IF NOT EXISTS report_way ON report(way_id, state);
CREATE INDEX IF NOT EXISTS report_seen ON report(seen_at);
CREATE VIRTUAL TABLE IF NOT EXISTS report_box USING rtree(id, x0, x1, y0, y1);
CREATE TABLE IF NOT EXISTS watch(key TEXT PRIMARY KEY, kind TEXT, ref INTEGER, name TEXT, added TEXT);
CREATE TABLE IF NOT EXISTS feed(name TEXT PRIMARY KEY, tried TEXT, worked TEXT, found INTEGER, note TEXT);
CREATE TABLE IF NOT EXISTS read_already(url TEXT PRIMARY KEY, at TEXT);
CREATE TABLE IF NOT EXISTS hashtag(
  tag TEXT PRIMARY KEY, shown TEXT, tier TEXT,
  state TEXT,                               -- on, off (by you), paused (never useful), noticed (not followed yet)
  origin TEXT,                              -- start, you, agent
  seen INTEGER DEFAULT 0, useful INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS feature(media_id INTEGER PRIMARY KEY, n INTEGER, points BLOB, descr BLOB);
"""

# Columns added after the first version. Old files get them the next time they are opened.
ADDED = {
    "way": {"state": "TEXT", "lanes": "TEXT", "width": "TEXT", "smoothness": "TEXT", "sidewalk": "TEXT",
            "lit": "TEXT", "bridge": "INTEGER"},
    "media": {"heading": "REAL", "pano": "INTEGER", "pos_m": "REAL", "side": "TEXT", "precision": "TEXT",
              "seen_at": "TEXT", "flag": "TEXT", "options": "TEXT", "checked": "TEXT", "guess": "TEXT", "hashtags": "TEXT",
              # Copies kept in the storage folder: paths inside it, never full paths, so the folder can move.
              "file_url": "TEXT", "file": "TEXT", "preview": "TEXT", "bytes": "INTEGER", "clip": "INTEGER", "clip_at": "REAL",
              # replaced_by: the newer picture of the same view. gone: you deleted the file from the Replaced
              # folder (1), or only the small copy is left (2).
              "replaced_by": "INTEGER", "gone": "INTEGER"},
}


def _upgrade(con):
    for table, cols in ADDED.items():
        have = {r[1] for r in con.execute(f"PRAGMA table_info({table})")}
        new = [c for c in cols if c not in have]
        for c in new:
            con.execute(f"ALTER TABLE {table} ADD COLUMN {c} {cols[c]}")
        if table == "way" and new and len(have) > 1 and con.execute("SELECT COUNT(*) FROM loaded").fetchone()[0]:
            con.execute("DELETE FROM loaded")  # visited areas are fetched again to fill the new columns
        if table == "media" and "seen_at" in new:
            con.execute("UPDATE media SET seen_at=taken_at, precision=CASE WHEN way_id IS NULL THEN 'area' ELSE 'spot' END")
        if table == "media" and "file_url" in new:
            con.execute("UPDATE media SET file_url=thumb WHERE kind='photo' AND source IN ('Wikimedia Commons','Panoramax')")
    con.commit()

WRITE = threading.RLock()  # SQLite allows one writer at a time
_upgrading = threading.Lock()
_local = threading.local()


def connect(path=None) -> sqlite3.Connection:
    """One connection per thread."""
    path = str(path or DB_PATH)
    con = getattr(_local, "con", None)
    if con is None or _local.path != path:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(path, timeout=60)
        con.row_factory = sqlite3.Row
        try:
            # WAL lets the map keep reading while the agent writes. Some shared
            # or network folders cannot do it; the default mode works there too.
            con.execute("PRAGMA journal_mode=WAL").fetchone()
            con.execute("PRAGMA synchronous=NORMAL")
        except sqlite3.OperationalError:
            pass
        con.execute("PRAGMA cache_size=-65536")
        con.executescript(SCHEMA)
        with _upgrading:
            _upgrade(con)
        _local.con, _local.path = con, path
    return con


def close():
    con = getattr(_local, "con", None)
    if con is not None:
        con.close()
        _local.con = None


def meta(con, key, default=None):
    row = con.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return row[0] if row else default


def set_meta(con, key, value):
    con.execute("INSERT OR REPLACE INTO meta VALUES(?,?)", (key, str(value)))


def bump(con):
    """Mark the map as changed, so cached tiles are thrown away."""
    set_meta(con, "version", int(meta(con, "version", 0)) + 1)

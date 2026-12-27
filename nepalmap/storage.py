"""Where heavy files live: a folder in your Google Drive, or on an external drive.

The laptop keeps the code and one index file. Photos, clips, the road download and
backups go to the storage folder. It is an ordinary folder, so the Google Drive app
does the uploading and no Google keys are needed. If the folder is away (app not
running, drive unplugged), the map keeps working and shows pictures from the web.

    Inbox/     drop your own photos, clips and GPX tracks here
    Photos/    by district, city and street
    Clips/     your videos
    Previews/  small copies that load fast in the map
    Maps/      the road download
    Backups/   weekly copies of the index
    Replaced/  everything a newer file has taken the place of, for you to keep or delete

The map never deletes a stored file by itself.
"""
from __future__ import annotations

import gzip
import json
import os
import re
import shutil
import sqlite3
import sys
import time
import uuid
from pathlib import Path

from . import db, net, sources, street

NAME = "Nepal_map_files"
MARK = ".nepal-map.json"
OLD = "Replaced"
PARTS = ("Inbox", "Photos", "Clips", "Previews", "Maps", "Backups", OLD)
LAPTOP_MIN = 3e9  # never fill the laptop: Drive keeps files on it until they're uploaded
# Only these may be copied: open licences, and your own files. Everything else stays a link.
COPY = ("Wikimedia Commons", "Panoramax", "Mapillary")
PHOTO_MAX, CLIP_MAX = 25_000_000, 300_000_000


def folder():
    """The storage folder, or None when none is set or it can't be reached right now."""
    p = sources.config("storage_folder")
    if not p:
        return None
    p = Path(p).expanduser()
    try:
        return p if (p / MARK).is_file() else None  # the mark tells a real folder from an empty mount point
    except OSError:
        return None


def limit():
    return float(sources.config("storage_limit_gb", 10)) * 1e9


def choices():
    """Places this computer offers: (kind, label, path)."""
    out, home = [], Path.home()
    if sys.platform == "darwin":
        for g in sorted((home / "Library" / "CloudStorage").glob("GoogleDrive-*")):
            inside = [d for d in _dirs(g) if not d.name.startswith(".") and "shared" not in d.name.lower()]
            mine = next((d for d in inside if d.name == "My Drive"), inside[0] if inside else None)
            if mine:
                out.append(("drive", f"Google Drive ({g.name.split('-', 1)[1]})", mine))
        for v in _dirs(Path("/Volumes")):
            if not v.is_symlink() and not v.name.startswith((".", "com.apple")) and os.access(v, os.W_OK):
                out.append(("external", f"External drive ({v.name})", v))
    for m in sorted(home.glob("My Drive*")):
        if m.is_dir():
            out.append(("drive", f"Google Drive ({m.name})", m))
    return out


def _dirs(p):
    try:
        return [d for d in sorted(p.iterdir()) if d.is_dir()]
    except OSError:
        return []


def connect(place, limit_gb=None):
    """Make the storage folder in a place and remember it."""
    place = Path(place).expanduser()
    if not place.is_dir():
        raise ValueError(f"{place} isn't a folder")
    root = place if place.name == NAME else place / NAME
    for part in PARTS:
        (root / part).mkdir(parents=True, exist_ok=True)
    if not (root / MARK).exists():
        (root / MARK).write_text(json.dumps({"id": uuid.uuid4().hex, "made": sources.nepal_now()}), encoding="utf-8")
    new = {"storage_folder": str(root)}
    if limit_gb:
        new["storage_limit_gb"] = limit_gb
    sources.set_config(**new)
    return root


def used(con):
    return con.execute("SELECT COALESCE(SUM(bytes),0) FROM media WHERE COALESCE(gone,0)=0").fetchone()[0]


def room(con, need=0):
    """None when there is room, or a plain reason why not."""
    if used(con) + need > limit():
        return f"The storage limit of {limit() / 1e9:.0f} GB is reached. Delete what you don't need from the {OLD} folder, or raise storage_limit_gb in config.json."
    root = folder()
    if root and shutil.disk_usage(root).free < need + 1e9:
        return "The storage drive is almost full."
    if shutil.disk_usage(Path.home()).free < LAPTOP_MIN + need:
        return "The laptop's disk is almost full, so copying has paused."
    return None


def safe(name, fallback="Unnamed"):
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', " ", name or "").strip(" .")
    return " ".join(name.split())[:60] or fallback


def shelf(con, m, top):
    """Folder for a file: Photos/Kaski/Pokhara/Lakeside Road"""
    from . import roads
    chain = roads.areas(con).chain(m["unit_id"]) if m["unit_id"] else []
    w = con.execute("SELECT name, ref FROM way WHERE id=?", (m["way_id"],)).fetchone() if m["way_id"] else None
    if not chain:
        return Path(top) / "Place unknown"
    out = Path(top) / safe(chain[1]["name"] if len(chain) > 1 else "") / safe(chain[0]["name"])
    return out / safe((w["name"] or w["ref"]) if w else None, "Unnamed streets") if m["way_id"] else out


def free_name(path):
    """The path, or 'name 2.jpg' when something is already there."""
    n, out = 2, path
    while out.exists():
        out = path.with_name(f"{path.stem} {n}{path.suffix}")
        n += 1
    return out


def inside(rel):
    """Full path of a stored file, or None when it's missing or the folder is away."""
    root = folder()
    if not root or not rel:
        return None
    p = (root / rel).resolve()
    return p if root.resolve() in p.parents and p.is_file() else None


def sync(con, say=print, count=150):
    """Copy open-licensed pictures and clips that aren't stored yet, newest first. Returns (copied, note)."""
    root = folder()
    if not root:
        return 0, "The storage folder isn't reachable." if sources.config("storage_folder") else None
    done, failed = 0, 0
    q = ("SELECT * FROM media WHERE file IS NULL AND replaced_by IS NULL AND source IN (%s) AND kind IN ('photo','video') AND way_id IS NOT NULL "
         "AND status IN ('auto','accepted') AND (file_url IS NOT NULL OR source='Mapillary') ORDER BY seen_at DESC LIMIT ?" % ",".join("?" * len(COPY)))
    for m in con.execute(q, (*COPY, count)).fetchall():
        big = CLIP_MAX if m["kind"] == "video" else PHOTO_MAX
        why = room(con, big if m["kind"] == "video" else 2_000_000)
        if why:
            return done, why
        try:
            url = sources.mapillary_picture(m["source_id"]) if m["source"] == "Mapillary" else m["file_url"]
            where = root / shelf(con, m, "Clips" if m["kind"] == "video" else "Photos")
            where.mkdir(parents=True, exist_ok=True)
            stem = safe(f"{(m['seen_at'] or 'no date')[:10]} {m['source']} {m['source_id']}")
            path, size = net.save(url, where, stem, big)
            _credit(where, path.name, m)
        except (net.NetError, OSError) as e:
            failed += 1
            with db.WRITE, con:  # don't try a broken link for ever
                con.execute("UPDATE media SET file_url=NULL WHERE id=? AND ?", (m["id"], isinstance(e, net.NetError) and "answered 4" in str(e)))
            if failed >= 8:
                return done, f"Copying stopped after several failures. The last one: {e}"
            continue
        with db.WRITE, con:
            con.execute("UPDATE media SET file=?, bytes=? WHERE id=?", (path.relative_to(root).as_posix(), size, m["id"]))
        done += 1
    if done:
        say(f"Copied {done} files to {root.parent.name}/{root.name}")
    return done, None


def _credit(where, name, m):
    """Open licences ask for credit, so it stays next to the files."""
    with open(where / "credits.csv", "a", encoding="utf-8") as f:
        f.write(",".join('"' + str(v or "").replace('"', "'") + '"' for v in (name, m["author"], m["license"], m["url"])) + "\n")


# ---- Older files make way for newer ones --------------------------------

def _newer_views(con):
    """{old picture id: id of a newer picture of the same view}

    The same view means the same street, within 20 m, looking the same way, on a later day.
    A picture with an unknown direction is never counted as replaced, because the newer one may
    show something else. Neither is one that documents a problem that is still open."""
    out = {}
    busy = [r[0] for r in con.execute(
        "SELECT way_id FROM media WHERE kind='photo' AND precision='spot' AND seen_at IS NOT NULL AND status IN ('auto','accepted','removed') "
        "GROUP BY way_id HAVING COUNT(DISTINCT substr(seen_at,1,10))>1")]
    for way in busy:
        rows = con.execute(
            "SELECT id, substr(seen_at,1,10) AS day, pos_m, heading, side, COALESCE(pano,0) AS pano, status, EXISTS(SELECT 1 FROM report r "
            "WHERE r.media_id=media.id AND r.state='open' AND r.status IN ('auto','accepted')) AS proof FROM media "
            "WHERE way_id=? AND kind='photo' AND precision='spot' AND flag IS NULL AND pos_m IS NOT NULL AND seen_at IS NOT NULL "
            "AND status IN ('auto','accepted','removed') ORDER BY day DESC", (way,)).fetchall()
        for i, old in enumerate(rows):
            if old["proof"]:
                continue
            for new in rows[:i]:
                if new["day"] > old["day"] and new["status"] != "removed" and abs(new["pos_m"] - old["pos_m"]) <= street.HERE and _same_view(new, old):
                    out[old["id"]] = new["id"]
                    break
    # A drive is replaced once every one of its street views is.
    for c in con.execute("SELECT DISTINCT clip FROM media WHERE clip IS NOT NULL").fetchall():
        frames = [r[0] for r in con.execute("SELECT id FROM media WHERE clip=? AND status<>'rejected'", (c[0],))]
        if frames and all(f in out for f in frames):
            out[c[0]] = out[frames[-1]]
    return out


def _same_view(new, old):
    if new["pano"]:
        return True  # a full-circle photo shows every direction
    if old["pano"]:
        return False
    if new["heading"] is not None and old["heading"] is not None:
        return abs(street.angle(new["heading"], old["heading"])) <= 45
    return new["heading"] is None and old["heading"] is None and new["side"] is not None and new["side"] == old["side"]


def _move(con, root, m, column, where, name=None):
    """Move one stored file and remember its new place."""
    path = inside(m[column])
    if path is None:
        return False
    where.mkdir(parents=True, exist_ok=True)
    new = free_name(where / (name or path.name))
    path.rename(new)
    try:
        with db.WRITE, con:
            con.execute(f"UPDATE media SET {column}=? WHERE id=?", (new.relative_to(root).as_posix(), m["id"]))
    except Exception:
        new.rename(path)  # the index must always know where a file is
        raise
    track = path.with_suffix(".gpx")
    if column == "file" and m["kind"] == "video" and track.is_file():
        track.rename(free_name(new.with_suffix(".gpx")))
    return True


def tidy(con, say=print):
    """Move files that a newer picture has replaced into one folder. Returns how many were moved."""
    root, newer, moved = folder(), _newer_views(con), 0
    before = {r["id"]: r["replaced_by"] for r in con.execute("SELECT id, replaced_by FROM media WHERE replaced_by IS NOT NULL")}
    with db.WRITE, con:
        con.executemany("UPDATE media SET replaced_by=? WHERE id=?", [(n, o) for o, n in newer.items() if before.get(o) != n]
                        + [(None, o) for o in before if o not in newer])
    if not root:
        return 0
    old = root / OLD
    for m in con.execute("SELECT * FROM media WHERE (file IS NOT NULL OR preview IS NOT NULL) AND (replaced_by IS NOT NULL "
                         "OR file LIKE ? OR preview LIKE ?)", (OLD + "/%", OLD + "/%")).fetchall():
        for column in ("file", "preview"):
            if not m[column]:
                continue
            put_away = m[column].startswith(OLD + "/")
            if m["replaced_by"] and not put_away:
                place = shelf(con, m, "")
                stem = re.sub(r"^\d{4}-\d\d-\d\d ", "", Path(m[column]).stem)
                label = safe(f"{(m['seen_at'] or 'no date')[:10]} {', '.join(reversed(place.parts[1:]))}", "Unknown place")
                extra = " (small copy)" if column == "preview" and m["file"] else ""
                if _move(con, root, m, column, old, f"{label} - {safe(stem)}{extra}{Path(m[column]).suffix}"):
                    moved += column == "file" or not m["file"]
                    if column == "file" and m["source"] in COPY:
                        r = con.execute("SELECT file FROM media WHERE id=?", (m["id"],)).fetchone()
                        _credit(old, Path(r[0]).name, m)
            elif not m["replaced_by"] and put_away:  # the newer one was removed, so this one is current again
                _move(con, root, m, column, root / "Previews" if column == "preview" else root / shelf(con, m, "Clips" if m["kind"] == "video" else "Photos"))
    _notice_deleted(con)
    if moved:
        say(f"Moved {moved} older files to the {OLD} folder")
    return moved


def _notice_deleted(con):
    """See which files you deleted from the Replaced folder, so they stop counting and showing. Reversed if a file comes back."""
    for m in con.execute("SELECT * FROM media WHERE replaced_by IS NOT NULL AND (file IS NOT NULL OR preview IS NOT NULL)").fetchall():
        there = [bool(inside(m[c])) for c in ("file", "preview") if m[c]]
        gone = 1 if not any(there) else 2 if m["file"] and not there[0] else 0  # 2: only the small copy is left
        if gone == (m["gone"] or 0):
            continue
        status = m["status"]
        if m["source"] == "My files":  # others can still be shown from the web
            status = "removed" if gone == 1 else "accepted" if m["checked"] else "auto"
        with db.WRITE, con:
            con.execute("UPDATE media SET gone=?, status=? WHERE id=?", (gone, status, m["id"]))


def put_away(path):
    """Move any older file, such as a backup or an old road download, to the Replaced folder."""
    root = folder()
    if root and path.is_file():
        (root / OLD).mkdir(exist_ok=True)
        path.rename(free_name(root / OLD / path.name))


def backup(con, every_days=7, keep=3):
    """A compressed copy of the index, once a week. The live index never sits in a synced folder: syncing would damage it."""
    root = folder()
    if not root:
        return None
    old = sorted((root / "Backups").glob("nepal_*.db.gz"))
    if old and time.time() - old[-1].stat().st_mtime < every_days * 86400:
        return None
    if room(con, db.DB_PATH.stat().st_size // 2 if db.DB_PATH.exists() else 0):
        return None
    plain = db.DB_PATH.with_suffix(".copy")
    try:
        with sqlite3.connect(plain) as copy:
            con.backup(copy)
        copy.close()
        out = root / "Backups" / f"nepal_{sources.nepal_now()[:10]}.db.gz"
        with open(plain, "rb") as a, gzip.open(out.with_suffix(".part"), "wb", 5) as b:
            shutil.copyfileobj(a, b, 1 << 20)
        out.with_suffix(".part").replace(out)
    finally:
        plain.unlink(missing_ok=True)
    for f in old[:max(0, len(old) + 1 - keep)]:
        put_away(f)
    return out


def state(con):
    """For the Sources page."""
    from . import inbox
    root = folder()
    waiting = len(inbox.waiting(root)) if root else 0
    replaced = [f.stat().st_size for f in (root / OLD).glob("*") if f.is_file() and not f.name.startswith(".") and f.name != "credits.csv"] \
        if root and (root / OLD).is_dir() else []
    return dict(set=bool(sources.config("storage_folder")), reachable=bool(root), path=sources.config("storage_folder"), used=used(con),
                limit=limit(), files=con.execute("SELECT COUNT(*) FROM media WHERE file IS NOT NULL").fetchone()[0], inbox=waiting,
                replaced=len(replaced), replaced_size=sum(replaced),
                note=room(con) if root else None)

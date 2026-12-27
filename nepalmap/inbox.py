"""Your own photos and clips: drop them in the storage folder's Inbox and they find their street.

Photos carry GPS, date and camera direction. Phone clips carry one position. For a drive,
put a GPX track with the same name next to the clip and it becomes street view for every
25 metres. A folder name such as "Inbox/Kalanki" is used as a hint when a file has no GPS.
Files are moved, never deleted.
"""
from __future__ import annotations

import datetime
import math
import re
import struct
import time
import xml.etree.ElementTree as ET
from pathlib import Path

from . import db, geo, sources, storage, street

try:
    from PIL import Image, ImageOps
    try:
        import pillow_heif
        pillow_heif.register_heif_opener()
    except ImportError:
        pass
except ImportError:
    Image = None
try:
    import cv2
except ImportError:
    cv2 = None

PHOTOS = {".jpg", ".jpeg", ".png", ".heic", ".heif", ".webp"}
CLIPS = {".mp4", ".mov", ".m4v", ".avi", ".mkv", ".webm"}
STEP_M = 25  # one still per this many metres of a drive
UTC = datetime.timezone.utc


def _iso(t):
    return t.astimezone(sources.NEPAL_TIME).strftime("%Y-%m-%dT%H:%M:%S")


def read_photo(path):
    """(position, heading, date) from a photo's own data. Any of them can be None."""
    with Image.open(path) as im:
        exif = im.getexif()
        gps, more = exif.get_ifd(0x8825), exif.get_ifd(0x8769)

    def degrees(v, ref):
        d = float(v[0]) + float(v[1]) / 60 + float(v[2]) / 3600
        return -d if ref in ("S", "W") else d
    at = heading = when = None
    try:
        at = degrees(gps[4], gps.get(3)), degrees(gps[2], gps.get(1))
        at = at if any(at) and all(math.isfinite(v) for v in at) else None
    except (KeyError, TypeError, ValueError, ZeroDivisionError, IndexError):
        pass
    try:
        heading = float(gps[17]) % 360
        heading = heading if math.isfinite(heading) else None
    except (KeyError, TypeError, ValueError, ZeroDivisionError):
        pass
    m = re.match(r"(\d{4}):(\d\d):(\d\d) (\d\d:\d\d:\d\d)", str(more.get(36867) or exif.get(306) or ""))
    if m and m[1] > "1990":
        when = f"{m[1]}-{m[2]}-{m[3]}T{m[4]}"
    return at, heading, when


def read_clip(path):
    """(position, start time in UTC) from an MP4 or MOV, as phones write them."""
    at = when = None
    try:
        with open(path, "rb") as f:
            end = path.stat().st_size
            pos = 0
            while pos + 8 <= end:
                f.seek(pos)
                size, kind = struct.unpack(">I4s", f.read(8))
                if size == 1:
                    size = struct.unpack(">Q", f.read(8))[0]
                elif size == 0:
                    size = end - pos
                if size < 8:
                    break
                if kind == b"moov":
                    f.seek(pos)
                    data = f.read(min(size, 64_000_000))
                    m = re.search(rb"([+-]\d{2}\.\d{2,})([+-]\d{3}\.\d{2,})", data)
                    if m:
                        at = float(m[2]), float(m[1])
                    i = data.find(b"mvhd")
                    if i > 0:
                        sec = struct.unpack(">Q", data[i + 8:i + 16])[0] if data[i + 4] == 1 else struct.unpack(">I", data[i + 8:i + 12])[0]
                        t = datetime.datetime(1904, 1, 1, tzinfo=UTC) + datetime.timedelta(seconds=sec)
                        when = t if 2000 < t.year < 2100 else None
                    break
                pos += size
    except (OSError, struct.error, OverflowError):
        pass
    return at, when


def read_track(path):
    """A GPX file as [(seconds since 1970, lon, lat)]."""
    raw = path.read_bytes()
    if b"<!ENTITY" in raw:
        return []
    out = []
    try:
        root = ET.fromstring(raw)
    except ET.ParseError:
        return []
    for p in root.iter():
        if p.tag.rsplit("}", 1)[-1] != "trkpt":
            continue
        t = next((c.text for c in p if c.tag.rsplit("}", 1)[-1] == "time"), None)
        try:
            t = datetime.datetime.fromisoformat(t.strip().replace("Z", "+00:00"))
            out.append(((t if t.tzinfo else t.replace(tzinfo=UTC)).timestamp(), float(p.get("lon")), float(p.get("lat"))))
        except (AttributeError, TypeError, ValueError):
            continue
    return sorted(out)


def on_track(track, t):
    """(lon, lat) at a moment, or None outside the track."""
    if not track or t < track[0][0] - 2 or t > track[-1][0] + 2:
        return None
    for a, b in zip(track, track[1:]):
        if t <= b[0]:
            k = 0 if b[0] == a[0] else max(0, min(1, (t - a[0]) / (b[0] - a[0])))
            return a[1] + k * (b[1] - a[1]), a[2] + k * (b[2] - a[2])
    return track[-1][1:]


def small(image, path):
    """Save a picture at a size that loads fast."""
    image.thumbnail((1600, 1600))
    path.parent.mkdir(parents=True, exist_ok=True)
    image.convert("RGB").save(path, "JPEG", quality=82)


class Importer:
    def __init__(self, agent, root):
        self.agent, self.con, self.root, self.say = agent, agent.con, root, agent.say
        self.day = sources.nepal_now()[:10]

    def _record(self, it, extra, kind_folder, original=None):
        """Place one item, then file the original on its street's shelf."""
        words = extra.pop("hint", None)
        mid = self.agent.take(dict(it, tags=words), keep=True)
        if mid is None:
            return None
        if original is not None:
            m = self.con.execute("SELECT * FROM media WHERE id=?", (mid,)).fetchone()
            where = self.root / storage.shelf(self.con, m, kind_folder)
            where.mkdir(parents=True, exist_ok=True)
            new = storage.free_name(where / original.name)
            size = original.stat().st_size
            original.rename(new)
            extra.update(file=new.relative_to(self.root).as_posix(), bytes=size)
        with db.WRITE, self.con:
            self.con.execute(f"UPDATE media SET {','.join(k + '=?' for k in extra)} WHERE id=?", (*extra.values(), mid))
        return mid

    def _item(self, path, kind, title, at, heading, when, suffix=""):
        # The name alone could repeat ("IMG_0001"), so the size and time are part of the id.
        s = path.stat()
        return sources.item("My files", f"{path.name}:{s.st_size}:{int(s.st_mtime)}{suffix}", kind, title, "https://local.invalid/",
                            lon=at and at[0], lat=at and at[1], heading=heading, seen_at=when, taken_at=when and when[:10])

    def _hint(self, path):
        folders = path.relative_to(self.root / "Inbox").parent.parts
        name = re.sub(r"[_\-]+", " ", path.stem)
        return " . ".join([*folders, "" if re.fullmatch(r"(?i)(img|vid|dsc|pxl|mvimg|gopr|dji|image|video|photo)?[\s\d]*", name) else name]).strip(" .")

    def photo(self, path):
        at, heading, when = read_photo(path)
        preview = Path("Previews") / f"{self.day} {storage.safe(path.stem)}.jpg"
        out = storage.free_name(self.root / preview)
        with Image.open(path) as im:
            small(ImageOps.exif_transpose(im), out)
        it = self._item(path, "photo", path.stem, at, heading, when)
        it["local"] = [out]
        return self._record(it, dict(preview=out.relative_to(self.root).as_posix(), hint=self._hint(path)), "Photos", path)

    def clip(self, path):
        at, start = read_clip(path)
        beside = next((path.with_suffix(e) for e in (".gpx", ".GPX") if path.with_suffix(e).exists()), None)
        track = read_track(beside) if beside else []
        video = cv2.VideoCapture(str(path))
        fps, frames = video.get(cv2.CAP_PROP_FPS) or 30, video.get(cv2.CAP_PROP_FRAME_COUNT) or 0
        length = frames / fps if frames > 0 else 0

        def still(second, name):
            video.set(cv2.CAP_PROP_POS_MSEC, second * 1000)
            ok, frame = video.read()
            if not ok:
                return None
            out = storage.free_name(self.root / "Previews" / f"{self.day} {storage.safe(path.stem)} {name}.jpg")
            small(Image.fromarray(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)), out)
            return out
        try:
            zero = start.timestamp() if start else None
            if track and (zero is None or on_track(track, zero) is None):
                zero = track[0][0]  # camera clock unknown or wrong: take the track's start as the clip's
            stops, last = [], None
            if track:
                for i in range(int(length) + 1):
                    p = on_track(track, zero + i)
                    if p and (last is None or geo.dist_m(*last, *p) >= STEP_M):
                        stops.append((i, p))
                        last = p
            at = stops[0][1] if stops else at
            when = _iso(datetime.datetime.fromtimestamp(zero, UTC)) if zero else None
            firsts = [s for s in (still(length * k, n) for k, n in ((0.2, "a"), (0.5, "b"), (0.8, "c"))) if s]
            it = self._item(path, "video", path.stem, at, None, when)
            it["local"] = firsts
            clip = self._record(it, dict(preview=firsts[0].relative_to(self.root).as_posix() if firsts else None, hint=self._hint(path)), "Clips", None)
            if clip is None:
                return None
            n, heading = 0, None
            for (i, p), nxt in zip(stops, stops[1:] + [None]):
                ahead = nxt[1] if nxt else None
                heading = street.bearing(p, ahead) if ahead else heading
                out = still(i, f"{i // 60:02d}m{i % 60:02d}s")
                if out is None:
                    continue
                f = self._item(path, "photo", f"{path.stem}, {i // 60}:{i % 60:02d}", p, heading,
                               _iso(datetime.datetime.fromtimestamp(zero + i, UTC)), f":{i}")
                f["local"] = [out]
                n += self._record(f, dict(preview=out.relative_to(self.root).as_posix(), bytes=out.stat().st_size, clip=clip, clip_at=i), "Photos") is not None
        finally:
            video.release()
        # The original moves last, once everything has been read from it.
        m = self.con.execute("SELECT * FROM media WHERE id=?", (clip,)).fetchone()
        where = self.root / storage.shelf(self.con, m, "Clips")
        where.mkdir(parents=True, exist_ok=True)
        size, new = path.stat().st_size, storage.free_name(where / path.name)
        path.rename(new)
        if beside:
            beside.rename(storage.free_name(where / beside.name))
        with db.WRITE, self.con:
            self.con.execute("UPDATE media SET file=?, bytes=? WHERE id=?", (new.relative_to(self.root).as_posix(), size, clip))
        self.say(f"  {path.name}: {n} street views" if track else f"  {path.name}: one position, no GPX track")
        return clip


def ready():
    return Image is not None and cv2 is not None


def run(agent, limit=200):
    """Import what's waiting. Returns (imported, note)."""
    root = storage.folder()
    if root is None:
        return 0, None
    there = waiting(root)
    files = [f for f in there if _settled(f)]
    if len(files) < len(there):
        time.sleep(6)  # some may still be on their way in
        files = [f for f in there if f.exists() and _settled(f)]
    if not files:
        return 0, None
    if not ready():
        return 0, "Files are waiting in the Inbox. Run this once to read them: python3 run.py setup"
    job, done, note = Importer(agent, root), 0, None
    agent.say(f"Inbox: {len(files)} files")
    for f in files[:limit]:
        try:
            done += (job.photo if f.suffix.lower() in PHOTOS else job.clip)(f) is not None
        except Exception as e:  # one damaged file must not hold up the rest
            note = f"{f.name} couldn't be read ({type(e).__name__}). It stays in the Inbox."
            agent.say("  " + note)
            _bad.add((f, f.stat().st_size) if f.exists() else None)
    return done, note


_sizes, _bad = {}, set()


def waiting(root):
    """Photos and clips in the Inbox, without the ones that already turned out to be damaged."""
    try:
        return [f for f in sorted((root / "Inbox").rglob("*")) if f.is_file() and not f.name.startswith(".")
                and f.suffix.lower() in PHOTOS | CLIPS and (f, f.stat().st_size) not in _bad]
    except OSError:
        return []


def _settled(f):
    """Has the file stopped growing? Files still being copied are left for the next round."""
    s = f.stat()
    now, old = time.time(), _sizes.get(f)
    if now - s.st_ctime > 60 or (old and old[0] == s.st_size and now - old[1] > 5):
        return True
    if not old or old[0] != s.st_size:
        _sizes[f] = (s.st_size, now)
    return False

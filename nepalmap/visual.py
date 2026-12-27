"""Recognises a place by comparing pictures.

Finds distinctive points (window corners, signs, roof lines) in a new picture and looks
for the same points, in the same arrangement, in street photos whose position is known.
Photos of different places rarely pass. Needs OpenCV: `python3 run.py setup`.
"""
from __future__ import annotations

from . import db, geo, net, sources

try:
    import cv2
    import numpy as np
except ImportError:
    cv2 = None

POINTS = 1500
SAME, SHARE = 45, 0.5  # matching points needed, and the share of them that must line up
MAX_COMPARE = 60  # street photos to compare per picture


def ready():
    return cv2 is not None


def describe(data):
    """(points, descriptors) of a picture, or None."""
    img = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_GRAYSCALE)
    if img is None:
        return None
    k = 1000 / max(img.shape)
    if k < 1:
        img = cv2.resize(img, None, fx=k, fy=k, interpolation=cv2.INTER_AREA)
    points, descr = cv2.SIFT_create(POINTS).detectAndCompute(img, None)
    if descr is None or len(points) < 30:
        return None
    return np.float32([p.pt for p in points]), descr.astype(np.uint8)


def compare(a, b):
    """How many distinctive points line up, and what share that is of those that looked alike."""
    pairs = cv2.BFMatcher().knnMatch(a[1].astype(np.float32), b[1].astype(np.float32), k=2)
    good = [p[0] for p in pairs if len(p) == 2 and p[0].distance < 0.75 * p[1].distance]
    if len(good) < 12:
        return 0, 0.0
    _, mask = cv2.findFundamentalMat(np.float32([a[0][m.queryIdx] for m in good]), np.float32([b[0][m.trainIdx] for m in good]),
                                     cv2.USAC_MAGSAC, 2.0, 0.999, 5000)
    n = int(mask.sum()) if mask is not None else 0
    return n, n / len(good)


def _known(con, row):
    """Distinctive points of a stored street photo, worked out once."""
    f = con.execute("SELECT * FROM feature WHERE media_id=?", (row["id"],)).fetchone()
    if f:
        return (np.frombuffer(f["points"], np.float32).reshape(-1, 2), np.frombuffer(f["descr"], np.uint8).reshape(-1, 128)) if f["n"] else None
    try:
        url = sources.mapillary_picture(row["source_id"]) if row["source"] == "Mapillary" else row["thumb"]
        found = describe(net.get_bytes(url)[1]) if url else None
    except net.NetError:
        return None  # try again another time
    with db.WRITE, con:
        con.execute("INSERT OR REPLACE INTO feature VALUES(?,?,?,?)",
                    (row["id"], len(found[0]) if found else 0, found[0].tobytes() if found else b"", found[1].tobytes() if found else b""))
    return found


def recognise(con, data, spots, reach=400):
    """The stored street photo showing the same place, searched around each (lon, lat). None if nothing passes."""
    if not ready():
        return None
    new = describe(data)
    if new is None:
        return None
    rows = {}
    for lon, lat in spots:
        x0, y0, x1, y1 = geo.around(lon, lat, reach)
        for r in con.execute(
                "SELECT m.* FROM media_box b JOIN media m ON m.id=b.id WHERE b.x1>=? AND b.x0<=? AND b.y1>=? AND b.y0<=? "
                "AND m.source IN ('Mapillary','Panoramax') AND m.way_id IS NOT NULL AND COALESCE(m.pano,0)=0 "
                "AND m.status IN ('auto','accepted')", (x0, x1, y0, y1)):
            rows[r["id"]] = (geo.dist_m(lon, lat, r["lon"], r["lat"]), r)
    best = None
    for _, r in sorted(rows.values(), key=lambda t: t[0])[:MAX_COMPARE]:
        old = _known(con, r)
        if old is None:
            continue
        n, share = compare(new, old)
        if n >= SAME and share >= SHARE and (best is None or n > best[0]):
            best = (n, r)
            if n > 200:
                break
    return best

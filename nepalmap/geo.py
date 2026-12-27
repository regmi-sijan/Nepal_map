"""Small geometry helpers. Coordinates are always (lon, lat) in degrees."""
from __future__ import annotations

import math
import sys
from array import array

SCALE = 1e7  # about 1 cm
M_PER_DEG = 111_195.0


def pack(coords) -> bytes:
    """Coordinates to compact little-endian int32 pairs."""
    a = array("i")
    for x, y in coords:
        a.append(round(x * SCALE))
        a.append(round(y * SCALE))
    if sys.byteorder == "big":
        a.byteswap()
    return a.tobytes()


def unpack(blob: bytes) -> list[tuple[float, float]]:
    a = array("i")
    a.frombytes(blob)
    if sys.byteorder == "big":
        a.byteswap()
    return [(a[i] / SCALE, a[i + 1] / SCALE) for i in range(0, len(a), 2)]


def dist_m(x1, y1, x2, y2) -> float:
    """Distance in metres. Accurate to well under 1% at the size of Nepal."""
    k = math.cos(math.radians((y1 + y2) / 2))
    return math.hypot((x2 - x1) * k, y2 - y1) * M_PER_DEG


def length_m(coords) -> float:
    return sum(dist_m(*a, *b) for a, b in zip(coords, coords[1:]))


def bbox(coords):
    xs = [c[0] for c in coords]
    ys = [c[1] for c in coords]
    return min(xs), min(ys), max(xs), max(ys)


def around(lon, lat, metres):
    """Bounding box reaching `metres` in every direction."""
    dy = metres / M_PER_DEG
    dx = dy / math.cos(math.radians(lat))
    return lon - dx, lat - dy, lon + dx, lat + dy


def snap(lon, lat, coords):
    """Nearest point on a line: (distance_m, lon, lat, segment_index)."""
    k = math.cos(math.radians(lat))
    best = (float("inf"), coords[0][0], coords[0][1], 0)
    for i, ((x1, y1), (x2, y2)) in enumerate(zip(coords, coords[1:])):
        dx, dy = (x2 - x1) * k, y2 - y1
        px, py = (lon - x1) * k, lat - y1
        d2 = dx * dx + dy * dy
        t = 0.0 if d2 == 0 else max(0.0, min(1.0, (px * dx + py * dy) / d2))
        d = math.hypot(px - t * dx, py - t * dy) * M_PER_DEG
        if d < best[0]:
            best = (d, x1 + t * (x2 - x1), y1 + t * (y2 - y1), i)
    return best


def in_ring(x, y, ring) -> bool:
    inside = False
    x1, y1 = ring[-1]
    for x2, y2 in ring:
        if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / (y2 - y1) + x1:
            inside = not inside
        x1, y1 = x2, y2
    return inside


def in_polygons(x, y, polygons) -> bool:
    """polygons: list of polygons, each a list of rings (outer ring first)."""
    return any(
        in_ring(x, y, rings[0]) and not any(in_ring(x, y, h) for h in rings[1:])
        for rings in polygons
    )


def simplify(pts, tol):
    """Douglas-Peucker on plain (x, y) tuples, without recursion."""
    if len(pts) < 3:
        return pts
    keep = bytearray(len(pts))
    keep[0] = keep[-1] = 1
    stack = [(0, len(pts) - 1)]
    tol2 = tol * tol
    while stack:
        a, b = stack.pop()
        if b - a < 2:
            continue
        x1, y1 = pts[a]
        dx, dy = pts[b][0] - x1, pts[b][1] - y1
        d2 = dx * dx + dy * dy
        worst, at = -1.0, a
        for i in range(a + 1, b):
            px, py = pts[i][0] - x1, pts[i][1] - y1
            if d2:
                t = max(0.0, min(1.0, (px * dx + py * dy) / d2))
                px -= t * dx
                py -= t * dy
            e = px * px + py * py
            if e > worst:
                worst, at = e, i
        if worst > tol2:
            keep[at] = 1
            stack += [(a, at), (at, b)]
    return [p for p, k in zip(pts, keep) if k]


# ---- Web Mercator tiles -------------------------------------------------

def to_world(lon, lat):
    """Longitude/latitude to 0..1 Web Mercator."""
    s = math.sin(math.radians(max(-85.05, min(85.05, lat))))
    return lon / 360 + 0.5, 0.5 - math.log((1 + s) / (1 - s)) / (4 * math.pi)


def tile_bounds(z, x, y, buffer=0.0):
    """(west, south, east, north) of a tile, optionally grown by a fraction."""
    n = 1 << z

    def lat(v):
        return math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * v / n))))

    return (
        (x - buffer) / n * 360 - 180,
        lat(y + 1 + buffer),
        (x + 1 + buffer) / n * 360 - 180,
        lat(y - buffer),
    )

"""Small vectorised geometry helpers (numpy only)."""

import numpy as np

EARTH_RADIUS_MILES = 3958.7613
EARTH_RADIUS_METERS = EARTH_RADIUS_MILES * 1609.344


def to_unit_xyz(lat_deg, lng_deg):
    """Lat/lng (degrees) -> 3D points on the unit sphere, shape (n, 3)."""
    lat = np.radians(np.asarray(lat_deg, dtype=float))
    lng = np.radians(np.asarray(lng_deg, dtype=float))
    cos_lat = np.cos(lat)
    return np.column_stack((cos_lat * np.cos(lng), cos_lat * np.sin(lng), np.sin(lat)))


def haversine_miles(lat1, lng1, lat2, lng2):
    lat1, lng1, lat2, lng2 = map(np.radians, (lat1, lng1, lat2, lng2))
    a = np.sin((lat2 - lat1) / 2) ** 2 + np.cos(lat1) * np.cos(lat2) * np.sin((lng2 - lng1) / 2) ** 2
    return 2 * EARTH_RADIUS_MILES * np.arcsin(np.sqrt(np.clip(a, 0.0, 1.0)))


def miles_to_chord(miles):
    """Great-circle distance in miles -> straight-line distance on the unit sphere."""
    return 2 * np.sin(np.asarray(miles) / (2 * EARTH_RADIUS_MILES))


def chord_to_miles(chord):
    return 2 * EARTH_RADIUS_MILES * np.arcsin(np.clip(np.asarray(chord) / 2, 0.0, 1.0))


def decode_polyline(encoded, precision=5):
    """Decode a Google-style encoded polyline (OSRM 'polyline') into an (n, 2) array of lat, lng.

    Each number is a run of 5-bit chunks (a chunk below 0x20 ends the run), zig-zag
    encoded, and each point is a difference from the previous one. Done with array
    operations: a coast-to-coast route has ~35k points, and a Python loop over the
    characters took longer than the rest of the request together.
    """
    b = np.frombuffer(encoded.encode("ascii"), dtype=np.uint8).astype(np.int64) - 63
    if len(b) == 0:
        return np.empty((0, 2))
    ends = np.flatnonzero(b < 0x20)                       # last chunk of each number
    if len(ends) == 0 or ends[-1] != len(b) - 1 or len(ends) % 2:
        raise ValueError("truncated polyline")
    starts = np.concatenate(([0], ends[:-1] + 1))
    place = np.arange(len(b)) - np.repeat(starts, ends - starts + 1)  # chunk number inside its run
    if place.max() > 11:
        raise ValueError("bad polyline")
    values = np.add.reduceat((b & 0x1F) << (5 * place), starts)
    deltas = (values >> 1) ^ -(values & 1)                # undo zig-zag
    return np.cumsum(deltas.reshape(-1, 2), axis=0) / 10 ** precision


def simplify_line(coords, tolerance_m, block=48):
    """Thin a line, keeping its shape (Douglas-Peucker): a point is dropped only if it
    lies within tolerance_m of the straight line between the points kept around it.

    Taking every k-th point is cheaper but cuts corners: on a coast-to-coast route the
    drawn line strayed up to 2 km from the road. This keeps points where the road
    bends and drops them where it is straight.

    Done in Web Mercator, the projection of the map the line is drawn on. The line
    starts as pieces of `block` segments; each round measures every open piece at once
    and splits those still too far off at their farthest point.
    """
    coords = np.asarray(coords, dtype=float)
    n = len(coords)
    if n < 3:
        return coords
    lat = np.radians(coords[:, 0])
    x = np.radians(coords[:, 1]) * EARTH_RADIUS_METERS
    y = np.log(np.tan(np.pi / 4 + lat / 2)) * EARTH_RADIUS_METERS
    limit = (tolerance_m / np.cos(lat.mean())) ** 2          # squared, in Mercator metres
    keep = np.zeros(n, dtype=bool)
    starts = np.arange(0, n - 1, block)
    ends = np.minimum(starts + block, n - 1)
    keep[starts] = keep[-1] = True
    while True:
        has_inner = ends - starts > 1
        starts, ends = starts[has_inner], ends[has_inner]
        if len(starts) == 0:
            return coords[keep]
        inner = ends - starts - 1                            # points strictly inside each piece
        first = np.cumsum(inner) - inner
        piece = np.repeat(np.arange(len(starts)), inner)     # the piece each inner point belongs to
        point = np.arange(len(piece)) - first[piece] + starts[piece] + 1
        ax, ay = x[starts], y[starts]
        dx, dy = x[ends] - ax, y[ends] - ay
        length2 = np.maximum(dx * dx + dy * dy, 1e-9)
        px, py = x[point] - ax[piece], y[point] - ay[piece]
        dx, dy = dx[piece], dy[piece]
        along = np.clip((px * dx + py * dy) / length2[piece], 0.0, 1.0)
        off2 = (px - along * dx) ** 2 + (py - along * dy) ** 2          # squared distance to the chord
        worst = np.maximum.reduceat(off2, first)
        at_worst = np.flatnonzero(off2 == worst[piece])
        at_worst = at_worst[np.diff(piece[at_worst], prepend=-1) != 0]  # the first one of each piece
        split = worst > limit
        cut = point[at_worst][split]
        keep[cut] = True
        starts, ends = np.concatenate((starts[split], cut)), np.concatenate((cut, ends[split]))

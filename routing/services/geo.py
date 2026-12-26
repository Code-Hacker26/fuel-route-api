"""Small vectorised geometry helpers (numpy only)."""

import numpy as np

EARTH_RADIUS_MILES = 3958.7613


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


def decode_polyline(encoded, precision=6):
    """Decode a Google-style encoded polyline (OSRM 'polyline6') into an (n, 2) array of lat, lng.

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


def downsample(coords, max_points=1500):
    """Keep every k-th point (plus the last) so the returned GeoJSON stays small."""
    coords = np.asarray(coords, dtype=float)
    if len(coords) <= max_points:
        return coords
    step = -(-len(coords) // max_points)
    picked = coords[::step]
    if not np.array_equal(picked[-1], coords[-1]):
        picked = np.vstack((picked, coords[-1:]))
    return picked

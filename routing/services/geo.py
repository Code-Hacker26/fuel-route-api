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
    """Decode a Google-style encoded polyline (OSRM 'polyline6') into [(lat, lng), ...]."""
    coords, index, lat, lng = [], 0, 0, 0
    factor = 10 ** precision
    length = len(encoded)
    while index < length:
        for is_lng in (False, True):
            shift = result = 0
            while True:
                b = ord(encoded[index]) - 63
                index += 1
                result |= (b & 0x1F) << shift
                shift += 5
                if b < 0x20:
                    break
            delta = ~(result >> 1) if result & 1 else result >> 1
            if is_lng:
                lng += delta
            else:
                lat += delta
        coords.append((lat / factor, lng / factor))
    return coords


def downsample(coords, max_points=1500):
    """Keep every k-th point (plus the last) so the returned GeoJSON stays small."""
    if len(coords) <= max_points:
        return list(coords)
    step = -(-len(coords) // max_points)
    out = list(coords[::step])
    if out[-1] != coords[-1]:
        out.append(coords[-1])
    return out

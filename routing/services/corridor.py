"""Find the stations that lie along a route, and how far along the route each one is.

1. Densify the route polyline so consecutive points are at most ~0.5 mile apart.
2. Put the route points in a KD-tree (on the unit sphere, so distances are true
   great-circle distances, no map projection needed).
3. For every station inside the route's bounding box, ask the tree for the
   nearest route point within the corridor width. That point gives the
   station's offset from the route and its mile marker.

For a coast-to-coast route this takes a few milliseconds.
"""

from dataclasses import dataclass

import numpy as np
from scipy.spatial import cKDTree

from .geo import EARTH_RADIUS_MILES, chord_to_miles, haversine_miles, miles_to_chord, to_unit_xyz


@dataclass
class RouteLine:
    lat: np.ndarray
    lng: np.ndarray
    mile: np.ndarray  # cumulative miles from the start at each point

    @property
    def total_miles(self):
        return float(self.mile[-1]) if len(self.mile) else 0.0


def densify(coords, max_step_miles=0.5, total_miles=None) -> RouteLine:
    """coords: list of (lat, lng). Returns a RouteLine with extra points on long segments.

    If total_miles (the provider's road distance) is given, mile markers are scaled
    to it, so they line up with the distance the provider reports.
    """
    pts = np.asarray(coords, dtype=float)
    if len(pts) < 2:
        raise ValueError("A route needs at least two points.")
    lat, lng = pts[:, 0], pts[:, 1]
    seg = haversine_miles(lat[:-1], lng[:-1], lat[1:], lng[1:])
    pieces = np.maximum(1, np.ceil(seg / max_step_miles).astype(int))

    # Split segment i into pieces[i] equal parts (vectorised; routes have ~35k points).
    seg_idx = np.repeat(np.arange(len(seg)), pieces)
    first = np.repeat(np.cumsum(pieces) - pieces, pieces)
    t = (np.arange(pieces.sum()) - first + 1) / np.repeat(pieces, pieces)
    dlat = np.concatenate((lat[:1], lat[seg_idx] + (lat[seg_idx + 1] - lat[seg_idx]) * t))
    dlng = np.concatenate((lng[:1], lng[seg_idx] + (lng[seg_idx + 1] - lng[seg_idx]) * t))

    steps = haversine_miles(dlat[:-1], dlng[:-1], dlat[1:], dlng[1:])
    mile = np.concatenate(([0.0], np.cumsum(steps)))
    if total_miles and mile[-1] > 0:
        mile *= total_miles / mile[-1]
    return RouteLine(dlat, dlng, mile)


@dataclass
class CorridorMatch:
    station_idx: np.ndarray   # indices into the station arrays
    offset_miles: np.ndarray  # distance from the route
    mile_marker: np.ndarray   # miles from the start, along the route


def stations_along_route(route: RouteLine, st_lat, st_lng, st_xyz, corridor_miles=10.0) -> CorridorMatch:
    if len(st_lat) == 0:
        empty = np.empty(0)
        return CorridorMatch(empty.astype(int), empty, empty)

    # Cheap prefilter: bounding box of the route, padded by the corridor width.
    pad_lat = corridor_miles / 69.0
    pad_lng = corridor_miles / (69.0 * max(np.cos(np.radians(np.abs(route.lat).max())), 0.2))
    in_box = (
        (st_lat >= route.lat.min() - pad_lat) & (st_lat <= route.lat.max() + pad_lat)
        & (st_lng >= route.lng.min() - pad_lng) & (st_lng <= route.lng.max() + pad_lng)
    )
    candidates = np.flatnonzero(in_box)
    if len(candidates) == 0:
        empty = np.empty(0)
        return CorridorMatch(candidates, empty, empty)

    # The tree is built for one request and queried once, so build it the quick way
    # (split at the midpoint, bigger leaves). The nearest points found are the same.
    tree = cKDTree(to_unit_xyz(route.lat, route.lng), leafsize=32, balanced_tree=False, compact_nodes=False)
    chord, nearest = tree.query(st_xyz[candidates], distance_upper_bound=float(miles_to_chord(corridor_miles)))
    hit = np.isfinite(chord)
    return CorridorMatch(
        station_idx=candidates[hit],
        offset_miles=chord_to_miles(chord[hit]),
        mile_marker=route.mile[nearest[hit]],
    )


__all__ = ["RouteLine", "densify", "stations_along_route", "CorridorMatch", "EARTH_RADIUS_MILES"]

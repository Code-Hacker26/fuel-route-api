"""In-memory copy of all stations, built once per process.

Requests never query the database for stations: the table (~6.5k rows) is read
once into numpy arrays, which makes the corridor search a few milliseconds.
"""

import threading
from dataclasses import dataclass

import numpy as np

from .geo import to_unit_xyz

_lock = threading.Lock()
_index = None


class StationsNotLoaded(Exception):
    """The stations table is empty (load_stations has not been run)."""

    def __init__(self):
        super().__init__("No fuel stations are loaded. Run: python manage.py load_stations")


@dataclass
class StationIndex:
    ids: np.ndarray        # OPIS ids
    lat: np.ndarray
    lng: np.ndarray
    price: np.ndarray      # USD per gallon
    xyz: np.ndarray        # unit-sphere coordinates for the KD-tree search
    records: list          # dicts with name/address/city/state, same order as the arrays

    def __len__(self):
        return len(self.ids)


def _build():
    from stations.models import TruckStop

    rows = list(
        TruckStop.objects.values_list(
            "opis_id", "name", "address", "city", "state", "retail_price", "lat", "lng"
        )
    )
    if not rows:
        empty = np.empty(0)
        return StationIndex(empty, empty, empty, empty, np.empty((0, 3)), [])
    ids, names, addresses, cities, states, prices, lats, lngs = zip(*rows)
    lat = np.array(lats, dtype=float)
    lng = np.array(lngs, dtype=float)
    records = [
        {"opis_id": i, "name": n, "address": a, "city": c, "state": s}
        for i, n, a, c, s in zip(ids, names, addresses, cities, states)
    ]
    return StationIndex(
        ids=np.array(ids),
        lat=lat,
        lng=lng,
        price=np.array([float(p) for p in prices]),
        xyz=to_unit_xyz(lat, lng),
        records=records,
    )


def get_station_index() -> StationIndex:
    global _index
    if _index is None:
        with _lock:
            if _index is None:
                _index = _build()
    return _index


def reset_station_index():
    """Call after the stations table changes (load_stations does this)."""
    global _index
    with _lock:
        _index = None

"""Offline geocoding of US places ("City, ST") to coordinates.

Both the fuel stations (City + State columns in the CSV) and the API inputs
("Chicago, IL") are resolved against the US Census Gazetteer, which ships with
the repo as data/us_places.csv. This keeps geocoding free, fast and out of the
request path: the only network call per request is the routing call.
"""

import csv
import difflib
import re
import unicodedata
from dataclasses import dataclass
from functools import lru_cache
from typing import NamedTuple
from pathlib import Path

import numpy as np
from django.conf import settings
from scipy.spatial import cKDTree

from .geo import chord_to_miles, to_unit_xyz

PLACES_FILE = Path(settings.BASE_DIR) / "data" / "us_places.csv"

STATE_NAMES = {
    "alabama": "AL", "alaska": "AK", "arizona": "AZ", "arkansas": "AR", "california": "CA",
    "colorado": "CO", "connecticut": "CT", "delaware": "DE", "district of columbia": "DC",
    "florida": "FL", "georgia": "GA", "hawaii": "HI", "idaho": "ID", "illinois": "IL",
    "indiana": "IN", "iowa": "IA", "kansas": "KS", "kentucky": "KY", "louisiana": "LA",
    "maine": "ME", "maryland": "MD", "massachusetts": "MA", "michigan": "MI", "minnesota": "MN",
    "mississippi": "MS", "missouri": "MO", "montana": "MT", "nebraska": "NE", "nevada": "NV",
    "new hampshire": "NH", "new jersey": "NJ", "new mexico": "NM", "new york": "NY",
    "north carolina": "NC", "north dakota": "ND", "ohio": "OH", "oklahoma": "OK", "oregon": "OR",
    "pennsylvania": "PA", "rhode island": "RI", "south carolina": "SC", "south dakota": "SD",
    "tennessee": "TN", "texas": "TX", "utah": "UT", "vermont": "VT", "virginia": "VA",
    "washington": "WA", "west virginia": "WV", "wisconsin": "WI", "wyoming": "WY",
}
STATE_CODES = set(STATE_NAMES.values())

_ABBREVIATIONS = [
    (r"\bsaint\b", "st"),
    (r"\bste\b", "st"),
    (r"\bft\b", "fort"),
    (r"\bmt\b", "mount"),
]


def place_key(name: str) -> str:
    """Normalise a place name so CSV spellings match Census spellings.

    "Saint Johns" / "St. Johns", "Mc Calla" / "McCalla" and "La Place" / "LaPlace"
    all end up with the same key.
    """
    s = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()  # "Cañon" -> "Canon"
    s = re.sub(r"\(.*?\)", " ", s.lower())
    s = re.sub(r"[^a-z0-9 ]", " ", s)
    for pattern, repl in _ABBREVIATIONS:
        s = re.sub(pattern, repl, s)
    return re.sub(r"\s+", "", s)


class GeocodingError(ValueError):
    """The input could not be turned into a US coordinate."""

    def __init__(self, message, suggestions=()):
        super().__init__(message)
        self.suggestions = list(suggestions)


@dataclass(frozen=True)
class Location:
    label: str
    lat: float
    lng: float


class Place(NamedTuple):
    name: str
    lat: float
    lng: float
    source: str  # "place" (city/town/CDP) or "cousub" (township / county subdivision)
    land_sqmi: float = 0.0  # land area, used to rank "did you mean" suggestions


@lru_cache(maxsize=1)
def _index():
    index = {}
    with open(PLACES_FILE, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            index[(row["state"], row["key"])] = Place(
                row["name"], float(row["lat"]), float(row["lng"]), row["source"],
                float(row.get("land_sqmi") or 0),
            )
    return index


def lookup(city: str, state: str):
    """Return the Place for a city/state pair, or None."""
    return _index().get((state.strip().upper(), place_key(city)))


@lru_cache(maxsize=1)
def _states_by_key():
    """place key -> [(state, Place)]: cities and towns before townships, bigger first."""
    out = {}
    for (state, key), place in _index().items():
        out.setdefault(key, []).append((state, place))
    for entries in out.values():
        entries.sort(key=lambda e: (e[1].source != "place", -e[1].land_sqmi))
    return out


@lru_cache(maxsize=None)
def _keys_in_state(state: str):
    """place key -> name for one state."""
    return {key: place.name for (st, key), place in _index().items() if st == state}


def cities_in_state(state: str) -> list:
    """Sorted place names in a state (for the form's city suggestions)."""
    return sorted(set(_keys_in_state(state.strip().upper()).values()))


def suggest(city: str, state: str, limit: int = 3) -> list:
    """Likely meant places for a "City, ST" that was not found.

    First close spellings in the same state ("Los Angles, CA" -> "Los Angeles, CA"),
    then the same name in other states ("New York, RI" -> "New York, NY").
    """
    key, state = place_key(city), state.strip().upper()
    in_state = _keys_in_state(state)
    close = difflib.get_close_matches(key, list(in_state), n=limit, cutoff=0.85)
    found = [f"{in_state[k]}, {state}" for k in close]
    found += [f"{place.name}, {st}" for st, place in _states_by_key().get(key, []) if st != state]
    return found[:limit]


_LATLNG = re.compile(r"^\s*([-+]?\d+(?:\.\d+)?)\s*,\s*([-+]?\d+(?:\.\d+)?)\s*$")
_COUNTRY = re.compile(r",\s*(usa|us|u\.s\.a?\.?|united states(?: of america)?)\s*$", re.IGNORECASE)

# A coordinate counts as "in the USA" if it is inside a rough bounding box AND within
# this distance of a place in the gazetteer. That rules out the open sea and most of
# Canada and Mexico; towns right across the border (Windsor, Tijuana) still pass.
NEAR_US_PLACE_MILES = 50.0


def _in_usa(lat, lng):
    contiguous = 24.0 <= lat <= 49.6 and -125.0 <= lng <= -66.5
    alaska = 51.0 <= lat <= 71.5 and -180.0 <= lng <= -129.0
    hawaii = 18.5 <= lat <= 22.5 and -160.5 <= lng <= -154.5
    return contiguous or alaska or hawaii


@lru_cache(maxsize=1)
def _place_tree():
    points = np.array([(p.lat, p.lng) for p in _index().values()])
    return cKDTree(to_unit_xyz(points[:, 0], points[:, 1]))


def miles_to_nearest_place(lat, lng) -> float:
    chord, _ = _place_tree().query(to_unit_xyz([lat], [lng])[0])
    return float(chord_to_miles(chord))


def warm_up():
    """Load the place table and its search tree (done once at server start)."""
    _place_tree()


def _first(mapping, *keys):
    for key in keys:
        if key in mapping:
            return mapping[key]
    raise KeyError(keys[0])


def geocode(value) -> Location:
    """Turn "City, ST", "City, State", "lat,lng" or {"lat":..,"lng":..} into a Location."""
    if isinstance(value, dict):
        try:
            lat = float(_first(value, "lat", "latitude"))
            lng = float(_first(value, "lng", "lon", "long", "longitude"))
        except (KeyError, TypeError, ValueError, OverflowError):
            raise GeocodingError("Coordinates must look like {\"lat\": 41.88, \"lng\": -87.63}.")
        return _checked(Location(f"{lat:.5f},{lng:.5f}", lat, lng))

    text = _COUNTRY.sub("", str(value).strip())  # "Portland, OR, USA" -> "Portland, OR"
    m = _LATLNG.match(text)
    if m:
        lat, lng = float(m.group(1)), float(m.group(2))
        return _checked(Location(f"{lat:.5f},{lng:.5f}", lat, lng))

    if "," not in text:
        raise GeocodingError(f"'{text}': use the form 'City, ST' (e.g. 'Dallas, TX').")
    city, state = (part.strip() for part in text.rsplit(",", 1))
    state = state.replace(".", "")  # "D.C." -> "DC"
    state = state.upper() if state.upper() in STATE_CODES else STATE_NAMES.get(state.lower(), "")
    if not state:
        raise GeocodingError(f"'{text}': '{text.rsplit(',', 1)[1].strip()}' is not a US state.")
    place = lookup(city, state)
    if not place:
        options = suggest(city, state)
        hint = f" Did you mean {' or '.join(options)}?" if options else ""
        raise GeocodingError(f"'{text}': place not found in the US Census gazetteer.{hint}", options)
    return Location(f"{place.name}, {state}", place.lat, place.lng)


def _checked(loc: Location) -> Location:
    if not (-90 <= loc.lat <= 90 and -180 <= loc.lng <= 180):
        raise GeocodingError("Latitude/longitude out of range.")
    if not _in_usa(loc.lat, loc.lng):
        raise GeocodingError(f"{loc.label} is outside the USA.")
    if miles_to_nearest_place(loc.lat, loc.lng) > NEAR_US_PLACE_MILES:
        raise GeocodingError(
            f"{loc.label} is outside the USA (no US place within {NEAR_US_PLACE_MILES:.0f} miles)."
        )
    return loc

"""Offline geocoding of US places ("City, ST") to coordinates.

Both the fuel stations (City + State columns in the CSV) and the API inputs
("Chicago, IL") are resolved against the US Census Gazetteer, which ships with
the repo as data/us_places.csv. This keeps geocoding free, fast and out of the
request path: the only network call per request is the routing call.
"""

import csv
import re
import unicodedata
from dataclasses import dataclass
from functools import lru_cache
from typing import NamedTuple
from pathlib import Path

from django.conf import settings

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


@lru_cache(maxsize=1)
def _index():
    index = {}
    with open(PLACES_FILE, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            index[(row["state"], row["key"])] = Place(
                row["name"], float(row["lat"]), float(row["lng"]), row["source"]
            )
    return index


def lookup(city: str, state: str):
    """Return the Place for a city/state pair, or None."""
    return _index().get((state.strip().upper(), place_key(city)))


_LATLNG = re.compile(r"^\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*$")

# Rough bounding box for the contiguous US + Alaska + Hawaii.
def _in_usa(lat, lng):
    contiguous = 24.0 <= lat <= 49.6 and -125.0 <= lng <= -66.5
    alaska = 51.0 <= lat <= 71.5 and -180.0 <= lng <= -129.0
    hawaii = 18.5 <= lat <= 22.5 and -160.5 <= lng <= -154.5
    return contiguous or alaska or hawaii


def geocode(value) -> Location:
    """Turn "City, ST", "City, State", "lat,lng" or {"lat":..,"lng":..} into a Location."""
    if isinstance(value, dict):
        try:
            lat, lng = float(value["lat"]), float(value["lng"])
        except (KeyError, TypeError, ValueError):
            raise GeocodingError("Coordinates must look like {\"lat\": 41.88, \"lng\": -87.63}.")
        return _checked(Location(f"{lat:.5f},{lng:.5f}", lat, lng))

    text = str(value).strip()
    m = _LATLNG.match(text)
    if m:
        lat, lng = float(m.group(1)), float(m.group(2))
        return _checked(Location(f"{lat:.5f},{lng:.5f}", lat, lng))

    if "," not in text:
        raise GeocodingError(f"'{text}': use the form 'City, ST' (e.g. 'Dallas, TX').")
    city, state = (part.strip() for part in text.rsplit(",", 1))
    state = state.upper() if state.upper() in STATE_CODES else STATE_NAMES.get(state.lower(), "")
    if not state:
        raise GeocodingError(f"'{text}': '{text.rsplit(',', 1)[1].strip()}' is not a US state.")
    place = lookup(city, state)
    if not place:
        raise GeocodingError(f"'{text}': place not found in the US Census gazetteer.")
    return Location(f"{place.name}, {state}", place.lat, place.lng)


def _checked(loc: Location) -> Location:
    if not (-90 <= loc.lat <= 90 and -180 <= loc.lng <= 180):
        raise GeocodingError("Latitude/longitude out of range.")
    if not _in_usa(loc.lat, loc.lng):
        raise GeocodingError(f"{loc.label} is outside the USA.")
    return loc

"""Build data/us_places.csv from the US Census Gazetteer files.

Only needed if you want to regenerate the lookup table; the generated file is
committed. Source (public domain):
https://www.census.gov/geographies/reference-files/time-series/geo/gazetteer-files.html
  - 2025_Gaz_place_national.txt   (cities, towns, villages, CDPs)
  - 2025_Gaz_cousubs_national.txt (townships etc.; used only when no place matches)
"""

import csv
import re

from django.core.management.base import BaseCommand

from routing.services.geocoder import PLACES_FILE, STATE_CODES, place_key

# Census appends the legal/statistical type to the name ("Abbeville city").
SUFFIX = re.compile(
    r"\s+(city and borough|consolidated government( \(balance\))?|unified government( \(balance\))?|"
    r"metropolitan government( \(balance\))?|metro government( \(balance\))?|urban county|"
    r"charter township|city|town|township|village|borough|cdp|ccd|municipality|plantation|"
    r"gore|grant|location|purchase|unorganized territory|ut|precinct|district|division|"
    r"reservation|census subarea|comunidad|zona urbana)$",
    re.IGNORECASE,
)


# The Census "internal point" is the middle of a place's legal area. For a few cities
# that area is mostly water or wilderness, so the point is far from the city itself
# (San Francisco's includes the Farallon Islands, 30 miles out in the Pacific).
# These are the cities among ~120 well-known ones whose point was more than 10 miles
# from downtown (see tests/test_geo.py).
CITY_CENTRES = {
    ("CA", "San Francisco"): (37.7749, -122.4194),
    ("AK", "Anchorage"): (61.2181, -149.9003),
    ("AK", "Juneau"): (58.3019, -134.4197),
    ("LA", "New Orleans"): (29.9511, -90.0715),
    ("TX", "Corpus Christi"): (27.8006, -97.3964),
    ("TX", "Galveston"): (29.3013, -94.7977),
}

# Everyday names that differ from the Census name.
EXTRA_NAMES = {
    ("HI", "Urban Honolulu"): ["Honolulu"],
    ("NY", "New York"): ["New York City"],
    ("NV", "Carson"): ["Carson City"],   # the suffix rule below turns "Carson City" into "Carson"
}

GOVERNMENT = re.compile(r"(government|urban county)$", re.IGNORECASE)


def clean_name(name):
    """Yield the plain names a Census name should also be found under.

    "Abbeville city" -> "Abbeville"; "Boise City city" -> "Boise City", "Boise";
    "Indianapolis city (balance)" -> "Indianapolis";
    "Nashville-Davidson metropolitan government (balance)" -> "Nashville-Davidson", "Nashville";
    "Macon-Bibb County" -> "Macon"; "San Buenaventura (Ventura) city" -> ..., "Ventura".
    """
    name = name.strip()
    merged = name.endswith("(balance)")  # a city merged with its county
    if merged:
        name = name[: -len("(balance)")].strip()
        yield name
    for _ in range(2):
        merged = merged or bool(GOVERNMENT.search(name))
        stripped = SUFFIX.sub("", name)
        if stripped == name:
            break
        yield stripped
        name = stripped
    first, sep, rest = re.split(r"([-/,])", name, maxsplit=1) if re.search(r"[-/,]", name) else (name, "", "")
    if sep and (merged or rest.strip().lower().endswith("county")):
        yield first.strip()
    inside = re.search(r"\((.+?)\)", name)
    if inside:
        yield inside.group(1).strip()


def read_gazetteer(path):
    with open(path, newline="", encoding="utf-8") as f:
        reader = csv.reader(f, delimiter="|")
        header = [h.strip() for h in next(reader)]
        for values in reader:
            yield dict(zip(header, (v.strip() for v in values)))


class Command(BaseCommand):
    help = "Build data/us_places.csv from Census gazetteer files."

    def add_arguments(self, parser):
        parser.add_argument("--places", required=True)
        parser.add_argument("--cousubs", required=True)

    def handle(self, *args, **opts):
        best = {}  # (state, key) -> (priority, -land_area, name, lat, lng)

        def offer(state, raw_name, priority, row):
            land = float(row["ALAND"] or 0)
            lat, lng = float(row["INTPTLAT"]), float(row["INTPTLONG"])
            names = [raw_name] + list(clean_name(raw_name))
            names = names[1:] or names
            for plain in list(names):
                names += EXTRA_NAMES.get((state, plain), [])
            for plain in names:
                if (state, plain) in CITY_CENTRES and priority == 0:
                    lat, lng = CITY_CENTRES[(state, plain)]
            for i, name in enumerate(names):
                key = place_key(name)
                # first cleaned name is preferred over the doubly-stripped one
                cand = (priority, i, -land, name, lat, lng)
                if not key:
                    continue
                current = best.get((state, key))
                if current is None or cand < current:
                    best[(state, key)] = cand

        for row in read_gazetteer(opts["places"]):
            if row["USPS"] in STATE_CODES:
                offer(row["USPS"], row["NAME"], 0, row)
        for row in read_gazetteer(opts["cousubs"]):
            if row["USPS"] in STATE_CODES and not row["NAME"].lower().startswith("unorganized"):
                offer(row["USPS"], row["NAME"], 1, row)

        PLACES_FILE.parent.mkdir(parents=True, exist_ok=True)
        with open(PLACES_FILE, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["state", "key", "name", "lat", "lng", "source", "land_sqmi"])
            for (state, key), (prio, _, neg_land, name, lat, lng) in sorted(best.items()):
                w.writerow([state, key, name, f"{lat:.6f}", f"{lng:.6f}",
                            "place" if prio == 0 else "cousub", f"{-neg_land / 2_589_988:.2f}"])
        self.stdout.write(self.style.SUCCESS(f"Wrote {len(best):,} places to {PLACES_FILE}"))

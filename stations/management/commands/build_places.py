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


def clean_name(name):
    name = name.strip()
    for _ in range(2):  # "Boise City city" -> "Boise City" -> "Boise"
        stripped = SUFFIX.sub("", name)
        if stripped == name:
            break
        yield stripped
        name = stripped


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
            for i, name in enumerate(names[1:] or names):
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

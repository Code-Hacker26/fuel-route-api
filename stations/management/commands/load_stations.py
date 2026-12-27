"""Load the OPIS fuel price CSV into the TruckStop table.

    python manage.py load_stations [--csv data/fuel-prices-for-be-assessment.csv]

Steps: read CSV -> keep US states -> one row per OPIS id (highest price) ->
geocode City + State offline -> replace the table in one transaction.
"""

import csv
from decimal import Decimal
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand
from django.db import transaction

from routing.services.geocoder import STATE_CODES, lookup
from routing.services.station_index import reset_station_index
from stations.models import TruckStop

DEFAULT_CSV = Path(settings.BASE_DIR) / "data" / "fuel-prices-for-be-assessment.csv"


class Command(BaseCommand):
    help = "Load fuel stations and prices from the OPIS CSV."

    def add_arguments(self, parser):
        parser.add_argument("--csv", default=str(DEFAULT_CSV))

    def handle(self, *args, **opts):
        rows = 0
        non_us = 0
        # About 600 stations appear more than once with different prices (typically 9 cents
        # apart, up to 90). The file does not say which row is current, so plan with the
        # highest: the driver then never pays more per gallon than the plan says.
        cheapest = {}  # opis_id -> the row to keep
        with open(opts["csv"], newline="", encoding="utf-8-sig") as f:
            for row in csv.DictReader(f):
                rows += 1
                row = {k.strip(): (v or "").strip() for k, v in row.items()}
                if row["State"] not in STATE_CODES:
                    non_us += 1  # the file also has Canadian provinces
                    continue
                opis_id = int(row["OPIS Truckstop ID"])
                price = Decimal(row["Retail Price"])
                if opis_id not in cheapest or price > cheapest[opis_id]["price"]:
                    cheapest[opis_id] = {**row, "price": price}

        sources = {"place": 0, "cousub": 0}
        stops, unmatched = [], []
        for opis_id, row in cheapest.items():
            place = lookup(row["City"], row["State"])
            if not place:
                unmatched.append(f'{row["City"]}, {row["State"]}')
                continue
            sources[place.source] += 1
            stops.append(
                TruckStop(
                    opis_id=opis_id,
                    name=row["Truckstop Name"],
                    address=row["Address"],
                    city=row["City"],
                    state=row["State"],
                    rack_id=int(row["Rack ID"]) if row["Rack ID"].isdigit() else None,
                    retail_price=row["price"],
                    lat=place.lat,
                    lng=place.lng,
                    geocode_source=place.source,
                )
            )

        with transaction.atomic():
            TruckStop.objects.all().delete()
            TruckStop.objects.bulk_create(stops, batch_size=1000)
        reset_station_index()

        total = len(cheapest)
        self.stdout.write(f"CSV rows: {rows:,}  (non-US rows skipped: {non_us:,})")
        self.stdout.write(f"Unique US stations (highest listed price kept): {total:,}")
        self.stdout.write(
            f"Geocoded: {len(stops):,} ({len(stops) / total:.1%}) "
            f"- city/town {sources['place']:,}, township {sources['cousub']:,}"
        )
        if unmatched:
            sample = ", ".join(sorted(set(unmatched))[:15])
            self.stdout.write(self.style.WARNING(f"Not placed: {len(unmatched):,} e.g. {sample}"))
        self.stdout.write(self.style.SUCCESS("Stations loaded."))


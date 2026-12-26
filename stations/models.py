from django.db import models


class TruckStop(models.Model):
    """One fuel station from the OPIS price file, placed on the map.

    The CSV lists some stations several times with different prices; the loader
    keeps one row per OPIS id with the lowest retail price.
    """

    opis_id = models.PositiveIntegerField(unique=True)
    name = models.CharField(max_length=200)
    address = models.CharField(max_length=255)
    city = models.CharField(max_length=100)
    state = models.CharField(max_length=2, db_index=True)
    rack_id = models.PositiveIntegerField(null=True, blank=True)
    retail_price = models.DecimalField(max_digits=8, decimal_places=5)
    lat = models.FloatField()
    lng = models.FloatField()
    # "place" = matched a Census city/town, "cousub" = matched a township/county subdivision
    geocode_source = models.CharField(max_length=10)

    class Meta:
        ordering = ["opis_id"]

    def __str__(self):
        return f"{self.name} ({self.city}, {self.state}) ${self.retail_price}"

from django.conf import settings
from rest_framework import serializers


class LocationField(serializers.Field):
    """Accepts "City, ST", "lat,lng" or {"lat": .., "lng": ..}."""

    MAX_LENGTH = 100
    default_error_messages = {
        "invalid": "Use 'City, ST', 'lat,lng' or an object with lat and lng.",
        "too_long": "Place text is too long (100 characters at most).",
    }

    def to_internal_value(self, data):
        if isinstance(data, dict):
            return data
        if isinstance(data, str) and data.strip():
            if len(data.strip()) > self.MAX_LENGTH:
                self.fail("too_long")
            return data.strip()
        self.fail("invalid")

    def to_representation(self, value):
        return value


class RouteRequestSerializer(serializers.Serializer):
    start = LocationField()
    finish = LocationField()
    start_fuel_miles = serializers.FloatField(
        required=False, min_value=0, max_value=settings.FUEL_ROUTE["TANK_RANGE_MILES"],
        help_text="Fuel in the tank at the start, in miles of range. Default: full tank.",
    )
    stop_cost_usd = serializers.FloatField(
        required=False, min_value=0, max_value=500,
        help_text="Planning cost per extra stop. 0 = cheapest fuel regardless of stops. Default 10.",
    )
    reserve_miles = serializers.FloatField(
        required=False, min_value=0, max_value=settings.FUEL_ROUTE["TANK_RANGE_MILES"] / 2,
        help_text="Fuel the plan never uses, in miles of range. 0 = plan down to empty. Default 25.",
    )
    corridor_miles = serializers.FloatField(
        required=False, min_value=1, max_value=50,
        help_text="How far from the route a station may be. Default from settings (10).",
    )

"""Routing providers. Exactly one HTTP call per route.

OSRM (default): the public demo server, no API key. Car profile.
ORS: OpenRouteService "driving-hgv" (heavy goods vehicle) profile, which suits a
     trucking use case; needs a free ORS_API_KEY.
"""

import logging
from dataclasses import dataclass

import requests
from django.conf import settings

from .geo import decode_polyline


log = logging.getLogger(__name__)
METERS_PER_MILE = 1609.344

_session = requests.Session()
_session.headers["User-Agent"] = "fuel-route-api/1.0 (take-home demo)"


class RoutingError(Exception):
    """The routing provider failed or found no route."""


@dataclass
class Route:
    coords: list            # [(lat, lng), ...]
    distance_miles: float
    duration_seconds: float
    provider: str


class OSRMProvider:
    name = "osrm"

    def __init__(self, base_url, timeout):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    def route(self, start, finish) -> Route:
        url = (
            f"{self.base_url}/route/v1/driving/"
            f"{start.lng:.6f},{start.lat:.6f};{finish.lng:.6f},{finish.lat:.6f}"
        )
        # Full road geometry (the "simplified" overview has ~50 points coast to coast,
        # too coarse to match stations). polyline6 is ~5x smaller than GeoJSON.
        params = {"overview": "full", "geometries": "polyline6", "alternatives": "false", "steps": "false"}
        data = _get_json("GET", url, self.timeout, params=params)
        if data.get("code") != "Ok" or not data.get("routes"):
            raise RoutingError(f"OSRM found no route: {data.get('message') or data.get('code')}")
        r = data["routes"][0]
        coords = decode_polyline(r["geometry"], precision=6)
        return Route(coords, r["distance"] / METERS_PER_MILE, r["duration"], self.name)


class ORSProvider:
    name = "ors-hgv"
    url = "https://api.openrouteservice.org/v2/directions/driving-hgv/geojson"

    def __init__(self, api_key, timeout):
        if not api_key:
            raise RoutingError("ROUTING_PROVIDER=ors needs ORS_API_KEY.")
        self.api_key = api_key
        self.timeout = timeout

    def route(self, start, finish) -> Route:
        body = {"coordinates": [[start.lng, start.lat], [finish.lng, finish.lat]], "instructions": False}
        data = _get_json(
            "POST", self.url, self.timeout, json=body, headers={"Authorization": self.api_key}
        )
        try:
            feature = data["features"][0]
            summary = feature["properties"]["summary"]
            coords = [(lat, lng) for lng, lat in feature["geometry"]["coordinates"]]
        except (KeyError, IndexError) as exc:
            raise RoutingError(f"Unexpected ORS response: {exc}")
        return Route(coords, summary["distance"] / METERS_PER_MILE, summary["duration"], self.name)


def _get_json(method, url, timeout, **kwargs):
    try:
        resp = _session.request(method, url, timeout=timeout, **kwargs)
    except requests.RequestException as exc:
        log.warning("routing request failed: %s", exc)
        raise RoutingError(f"Routing service unreachable: {exc.__class__.__name__}")
    if resp.status_code >= 400:
        raise RoutingError(f"Routing service returned HTTP {resp.status_code}")
    try:
        return resp.json()
    except ValueError:
        raise RoutingError("Routing service returned invalid JSON")


def get_provider():
    cfg = settings.FUEL_ROUTE
    if cfg["PROVIDER"] == "ors":
        return ORSProvider(cfg["ORS_API_KEY"], cfg["HTTP_TIMEOUT_SECONDS"])
    return OSRMProvider(cfg["OSRM_URL"], cfg["HTTP_TIMEOUT_SECONDS"])

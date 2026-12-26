"""Routing providers. Exactly one HTTP call per route.

OSRM (default): the public demo server, no API key. Car profile.
ORS: OpenRouteService "driving-hgv" (heavy goods vehicle) profile, which suits a
     trucking use case; needs a free ORS_API_KEY.
"""

import logging
from dataclasses import dataclass

import numpy as np
import requests
from django.conf import settings

from .geo import decode_polyline


log = logging.getLogger(__name__)
METERS_PER_MILE = 1609.344

_session = requests.Session()
_session.headers["User-Agent"] = "fuel-route-api/1.0 (take-home demo)"


class RoutingError(Exception):
    """The routing provider failed (network, HTTP error, bad response)."""


class NoRouteError(RoutingError):
    """The provider answered: there is no drivable route between the two points."""


NO_ROUTE_MESSAGE = "No road route between these two places."
# OSRM moves each point to the nearest road. Further than this, the point is not a
# usable start or finish (in a lake, at sea, or deep in roadless country).
MAX_SNAP_MILES = 15.0


@dataclass
class Route:
    coords: np.ndarray      # shape (n, 2): lat, lng
    distance_miles: float
    duration_seconds: float
    provider: str
    outline: np.ndarray = None   # the same line with far fewer points, for maps (set by the planner)

    def __post_init__(self):
        self.coords = np.asarray(self.coords, dtype=float).reshape(-1, 2)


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
        # too coarse to match stations), as an encoded polyline with 5 decimals (about
        # 1 metre). That is plenty for a 10-mile corridor, ~6x smaller than GeoJSON and
        # 30% smaller than 6 decimals, which makes this call ~20 ms faster coast to coast.
        params = {"overview": "full", "geometries": "polyline", "alternatives": "false", "steps": "false"}
        status, data = _request_json("GET", url, self.timeout, params=params)
        code = data.get("code")
        # OSRM reports "no route" as HTTP 400 with a code in the JSON body
        # (e.g. Honolulu to Los Angeles, or a point with no road nearby).
        if code in ("NoRoute", "NoSegment"):
            raise NoRouteError(NO_ROUTE_MESSAGE)
        if status >= 400 or code != "Ok" or not data.get("routes"):
            raise RoutingError(_http_problem(status) if status >= 400 else f"OSRM answered: {code}")
        try:
            for end, waypoint in zip(("start", "finish"), data.get("waypoints") or []):
                moved = (waypoint.get("distance") or 0) / METERS_PER_MILE
                if moved > MAX_SNAP_MILES:
                    raise NoRouteError(f"The {end} point is {moved:.0f} miles from the nearest road.")
            r = data["routes"][0]
            coords = decode_polyline(r["geometry"], precision=5)
            return Route(coords, r["distance"] / METERS_PER_MILE, r["duration"], self.name)
        except (KeyError, TypeError, IndexError, AttributeError, ValueError) as exc:
            raise RoutingError(f"Unexpected OSRM response: {exc.__class__.__name__}")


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
        status, data = _request_json(
            "POST", self.url, self.timeout, json=body, headers={"Authorization": self.api_key}
        )
        if status == 404:  # ORS: no route found / no road near one of the points
            raise NoRouteError(NO_ROUTE_MESSAGE)
        if status >= 400:
            raise RoutingError(_http_problem(status))
        try:
            feature = data["features"][0]
            summary = feature["properties"]["summary"]
            coords = [(lat, lng) for lng, lat in feature["geometry"]["coordinates"]]
            return Route(coords, summary["distance"] / METERS_PER_MILE, summary["duration"], self.name)
        except (KeyError, TypeError, IndexError, ValueError) as exc:
            raise RoutingError(f"Unexpected ORS response: {exc.__class__.__name__}")


def _request_json(method, url, timeout, **kwargs):
    """One HTTP call. Returns (status, body as a dict); the body is {} if it is not JSON."""
    try:
        resp = _session.request(method, url, timeout=timeout, **kwargs)
    except requests.RequestException as exc:
        log.warning("routing request failed: %s", exc)
        raise RoutingError(f"Routing service unreachable: {exc.__class__.__name__}")
    try:
        data = resp.json()
    except ValueError:
        data = None
    if not isinstance(data, dict):
        if resp.status_code < 400:
            raise RoutingError("Routing service returned invalid JSON")
        data = {}
    return resp.status_code, data


def _http_problem(status):
    if status == 429:
        return "Routing service is busy (HTTP 429). Try again in a moment."
    return f"Routing service returned HTTP {status}"


def get_provider():
    cfg = settings.FUEL_ROUTE
    if cfg["PROVIDER"] == "ors":
        return ORSProvider(cfg["ORS_API_KEY"], cfg["HTTP_TIMEOUT_SECONDS"])
    return OSRMProvider(cfg["OSRM_URL"], cfg["HTTP_TIMEOUT_SECONDS"])

from urllib.parse import urlencode

from django.shortcuts import redirect, render
from django.urls import reverse
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from .serializers import RouteRequestSerializer
from .services.geocoder import STATE_CODES, STATE_NAMES, GeocodingError, cities_in_state
from .services.optimizer import NoFeasiblePlan
from .services.planner import plan_route
from .services.providers import NoRouteError, RoutingError
from .services.station_index import StationsNotLoaded, get_station_index


def _query(request):
    """Query params as a dict, ignoring blank values (e.g. empty form fields)."""
    return {k: v for k, v in request.GET.dict().items() if v.strip()}


def _flatten(errors):
    """{"start": ["This field is required."]} -> "start: This field is required." """
    parts = []
    for field, messages in errors.items():
        text = " ".join(str(m) for m in (messages if isinstance(messages, (list, tuple)) else [messages]))
        parts.append(text if field == "non_field_errors" else f"{field}: {text}")
    return " ".join(parts)


def _run(data):
    """Validate input and plan the route. Returns (body, http_status)."""
    serializer = RouteRequestSerializer(data=data)
    if not serializer.is_valid():
        return {"error": "invalid_request", "detail": _flatten(serializer.errors),
                "fields": serializer.errors}, status.HTTP_400_BAD_REQUEST
    v = serializer.validated_data
    try:
        result = plan_route(
            v["start"], v["finish"],
            start_fuel_miles=v.get("start_fuel_miles"),
            corridor_miles=v.get("corridor_miles"),
            stop_cost_usd=v.get("stop_cost_usd"),
            reserve_miles=v.get("reserve_miles"),
        )
        return result, 200
    except GeocodingError as exc:
        return {"error": "location_not_found", "field": getattr(exc, "field", None), "detail": str(exc),
                "suggestions": exc.suggestions}, 400
    except NoFeasiblePlan as exc:
        # "try" lists option values that would make the trip possible; "route" lets a
        # client draw the route and the stretch that cannot be crossed.
        body = {"error": "no_feasible_plan", "detail": " ".join(filter(None, [str(exc), getattr(exc, "hint", "")])),
                "gap": {"from_mile": round(exc.from_mile, 1), "to_mile": round(exc.to_mile, 1)},
                "try": getattr(exc, "ways_out", {})}
        for extra in ("start", "finish", "route"):
            if hasattr(exc, extra):
                body[extra] = getattr(exc, extra)
        return body, 422
    except StationsNotLoaded as exc:
        return {"error": "stations_not_loaded", "detail": str(exc)}, status.HTTP_503_SERVICE_UNAVAILABLE
    except NoRouteError as exc:
        return {"error": "no_route", "detail": str(exc)}, 422
    except RoutingError as exc:
        return {"error": "routing_failed", "detail": str(exc)}, status.HTTP_502_BAD_GATEWAY


class RouteView(APIView):
    """Plan a route with the cheapest fuel stops.

    POST /api/v1/route/  {"start": "New York, NY", "finish": "Los Angeles, CA"}
    GET  /api/v1/route/?start=New York, NY&finish=Los Angeles, CA
    """

    def post(self, request):
        body, code = _run(request.data)
        return Response(body, status=code)

    def get(self, request):
        body, code = _run(_query(request))
        return Response(body, status=code)


def route_map(request):
    """HTML map (Leaflet) of the same plan. Uses the cached result when available."""
    query = _query(request)
    body, code = _run(query)
    # "Did you mean" links: the same map with the misspelled field replaced.
    fixes = [
        {"label": label, "url": f"{reverse('route-map')}?{urlencode({**query, body['field']: label})}"}
        for label in body.get("suggestions") or [] if body.get("field")
    ]
    # One-click retries for a trip that is impossible as asked (see "try" in the API answer).
    retry_labels = {"start_fuel_miles": "Start with {} miles of fuel",
                    "corridor_miles": "Use stations up to {} miles from the route",
                    "reserve_miles": "Let the plan use the fuel reserve"}
    retries = [
        {"label": retry_labels[option].format(f"{value:g}"),
         "url": f"{reverse('route-map')}?{urlencode({**query, option: f'{value:g}'})}"}
        for option, value in (body.get("try") or {}).items()
    ]
    cheapest_url = f"{reverse('route-map')}?{urlencode({**query, 'stop_cost_usd': 0})}"
    return render(
        request, "routing/map.html",
        {"plan": body, "ok": code == 200, "error": body.get("detail"),
         "fixes": fixes, "retries": retries, "cheapest_url": cheapest_url},
        status=code,
    )


class PlacesView(APIView):
    """City names in a state, for the form's suggestions. GET /api/v1/places/?state=TX"""

    def get(self, request):
        state = request.query_params.get("state", "").strip().upper()
        if state not in STATE_CODES:
            return Response({"error": "invalid_state", "detail": "Use a two-letter state code, e.g. TX."},
                            status=status.HTTP_400_BAD_REQUEST)
        cities = cities_in_state(state)
        resp = Response({"state": state, "count": len(cities), "cities": cities})
        resp["Cache-Control"] = "public, max-age=86400"
        return resp


class HealthView(APIView):
    """200 when the stations are loaded, 503 when the table is empty."""

    def get(self, request):
        loaded = len(get_station_index())
        if not loaded:
            return Response({"status": "no_stations", "stations_loaded": 0,
                             "detail": str(StationsNotLoaded())}, status=status.HTTP_503_SERVICE_UNAVAILABLE)
        return Response({"status": "ok", "stations_loaded": loaded})


# States for the form's dropdowns. Hawaii is left out: no road route to the mainland.
_FORM_STATES = sorted(
    (code, name.title().replace(" Of ", " of "))
    for name, code in STATE_NAMES.items() if code != "HI"
)
_OPTIONAL_FIELDS = ("start_fuel_miles", "stop_cost_usd", "corridor_miles", "reserve_miles")


def home(request):
    """Start page: city + state form that opens the route map, plus links to the API.

    The form submits here; we turn city + state into "City, ST" and redirect to the
    map, so the map URL stays the same one the API returns as map_url.
    """
    q = request.GET
    form = {
        "start_city": q.get("start_city", "New York").strip(),
        "start_state": q.get("start_state", "NY"),
        "finish_city": q.get("finish_city", "Los Angeles").strip(),
        "finish_state": q.get("finish_state", "CA"),
    }
    error = None
    if "start_city" in q:
        if form["start_city"] and form["finish_city"]:
            params = {
                "start": f"{form['start_city']}, {form['start_state']}",
                "finish": f"{form['finish_city']}, {form['finish_state']}",
            }
            params.update({k: q[k] for k in _OPTIONAL_FIELDS if q.get(k, "").strip()})
            return redirect(f"{reverse('route-map')}?{urlencode(params)}")
        error = "Enter a city for both start and finish."
    return render(request, "routing/home.html",
                  {"states": _FORM_STATES, "form": form, "error": error})

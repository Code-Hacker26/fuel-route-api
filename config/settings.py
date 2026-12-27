"""Django settings for the fuel route API.

Everything that differs between environments comes from environment variables
(see .env.example). Defaults are set up for local development.
"""

import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent


def env_bool(name, default=False):
    return os.environ.get(name, str(default)).lower() in {"1", "true", "yes", "on"}


SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY", "dev-only-insecure-key-change-me")
DEBUG = env_bool("DJANGO_DEBUG", True)
ALLOWED_HOSTS = os.environ.get("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1").split(",")

INSTALLED_APPS = [
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "rest_framework",
    "stations",
    "routing",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.middleware.gzip.GZipMiddleware",  # the route GeoJSON compresses about 4x
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": os.environ.get("SQLITE_PATH", BASE_DIR / "db.sqlite3"),
    }
}

# Route results are cached so a repeated request never calls the routing API again.
CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
        "LOCATION": "fuel-route",
        # A coast-to-coast route is ~0.7 MB in the cache, a finished plan ~40 KB.
        "OPTIONS": {"MAX_ENTRIES": 500},
    }
}

REST_FRAMEWORK = {
    "DEFAULT_RENDERER_CLASSES": ["rest_framework.renderers.JSONRenderer"],
    "DEFAULT_PARSER_CLASSES": ["rest_framework.parsers.JSONParser"],
    # A public, read-only API: no login, no cookies.
    "DEFAULT_AUTHENTICATION_CLASSES": [],
    "DEFAULT_PERMISSION_CLASSES": [],
    "UNAUTHENTICATED_USER": None,
    "EXCEPTION_HANDLER": "routing.exceptions.api_exception_handler",
}

LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# --- Fuel route settings ---------------------------------------------------
FUEL_ROUTE = {
    # Vehicle
    "TANK_RANGE_MILES": float(os.environ.get("TANK_RANGE_MILES", 500)),
    "MILES_PER_GALLON": float(os.environ.get("MILES_PER_GALLON", 10)),
    # A station counts as "on the route" if it is within this many miles of it.
    "CORRIDOR_MILES": float(os.environ.get("CORRIDOR_MILES", 10)),
    # Planning cost of one extra stop (driver time, getting off the highway), USD.
    # Only used to choose stops; the response reports the real fuel money. 0 = cheapest fuel only.
    "STOP_COST_USD": float(os.environ.get("STOP_COST_USD", 10)),
    # Fuel the plan never uses: the truck reaches every pump and the finish with at
    # least this many miles left. 0 = plan down to an empty tank.
    "RESERVE_MILES": float(os.environ.get("RESERVE_MILES", 25)),
    # A station's distance from the route is measured in a straight line; roads are
    # longer. Miles driven to the pump = straight-line miles x this factor, each way.
    "DETOUR_FACTOR": float(os.environ.get("DETOUR_FACTOR", 1.3)),
    # Routing provider: "osrm" (no key needed) or "ors" (OpenRouteService, needs ORS_API_KEY).
    "PROVIDER": os.environ.get("ROUTING_PROVIDER", "osrm"),
    "OSRM_URL": os.environ.get("OSRM_URL", "https://router.project-osrm.org"),
    "ORS_API_KEY": os.environ.get("ORS_API_KEY", ""),
    "HTTP_TIMEOUT_SECONDS": float(os.environ.get("ROUTING_TIMEOUT", 15)),
    "CACHE_TTL_SECONDS": int(os.environ.get("ROUTE_CACHE_TTL", 60 * 60 * 6)),
}

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {"console": {"class": "logging.StreamHandler"}},
    "root": {"handlers": ["console"], "level": "INFO"},
}

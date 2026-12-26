"""
WSGI config for config project.

It exposes the WSGI callable as a module-level variable named ``application``.

For more information on this file, see
https://docs.djangoproject.com/en/6.1/howto/deployment/wsgi/
"""

import os
import threading

from django.core.wsgi import get_wsgi_application

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings')

application = get_wsgi_application()


def _warm_up():
    """Load the place table and the station arrays now, not on the first request."""
    try:
        from routing.services import geocoder, station_index
        geocoder.warm_up()
        station_index.get_station_index()
    except Exception:  # e.g. the database has not been migrated yet
        pass


threading.Thread(target=_warm_up, daemon=True).start()

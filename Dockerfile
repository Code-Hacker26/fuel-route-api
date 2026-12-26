FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 DJANGO_DEBUG=false
WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .
# Build the stations table at image build time, so the container starts ready.
RUN python manage.py migrate --noinput && python manage.py load_stations

EXPOSE 8000
# One process with threads: the route cache and the station arrays live in memory, so
# every request sees the same cache. To run several processes, point CACHES at Redis.
CMD ["gunicorn", "config.wsgi:application", "--bind", "0.0.0.0:8000", "--workers", "1", "--threads", "8"]

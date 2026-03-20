FROM python:3.11-slim

WORKDIR /app

# Install system dependencies for rasterio/pyproj
RUN apt-get update && apt-get install -y --no-install-recommends \
    libgdal-dev \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

EXPOSE 8000

# Production: set FLASK_SECRET, PUBLIC_HOST, KC_CLIENT_SECRET via env
# Development: set DEV_AUTH_BYPASS=1 to skip Keycloak
CMD ["python", "satellite_planner.py"]

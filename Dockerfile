# Single-image build for the nyc-housing pipeline.
# The static web viewer is served separately by nginx in docker-compose.yml.

FROM python:3.11-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# Install Python deps first so source edits don't bust this layer.
COPY requirements.txt pyproject.toml ./
RUN pip install -r requirements.txt

# Then the package itself (editable so the console script resolves to /app/src).
COPY src/ ./src/
COPY web/ ./web/
RUN pip install -e .

# Pipeline writes large caches and outputs; mount these as volumes from the host.
RUN mkdir -p /app/data/raw /app/data/processed /app/outputs
VOLUME ["/app/data", "/app/outputs"]

# `docker run nyc-housing all --boroughs MN` works thanks to the entrypoint.
ENTRYPOINT ["python", "-m", "nyc_housing.cli"]
CMD ["all"]

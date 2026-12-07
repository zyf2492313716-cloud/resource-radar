FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    RESOURCE_RADAR_HOME=/data \
    RADAR_HOST=0.0.0.0

WORKDIR /app

COPY config.json ./config.json
COPY scripts ./scripts

RUN useradd --create-home --uid 10001 app \
    && mkdir -p /data \
    && chown -R app:app /data /app

USER app
VOLUME ["/data"]
EXPOSE 8791

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD ["python", "-c", "import sys, urllib.request; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8791/health', timeout=3).status == 200 else 1)"]

CMD ["python", "scripts/radar_service.py"]

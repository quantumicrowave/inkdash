FROM python:3.12-slim

LABEL org.opencontainers.image.source="https://github.com/quantumicrowave/inkdash" \
      org.opencontainers.image.description="inkdash: e-paper dashboards for the Xteink X4"

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/config/pylib \
    INKDASH_CONFIG=/config \
    PORT=8080 \
    DEVICE_PORT=8081

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY inkdash ./inkdash
COPY docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh
RUN chmod +x /usr/local/bin/docker-entrypoint.sh

VOLUME /config
EXPOSE 8080 8081
HEALTHCHECK --interval=60s --timeout=5s CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/healthz')"
ENTRYPOINT ["docker-entrypoint.sh"]

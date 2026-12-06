# Steuerdienst: REST, MCP und WebSocket; liefert auch die Oberfläche (ui/) aus.
# Build-Kontext ist das Wurzelverzeichnis des Repos (siehe docker-compose.yml).
FROM python:3.12-slim

WORKDIR /app
COPY controller/pyproject.toml controller/pyproject.toml
COPY controller/hermes_tv controller/hermes_tv
RUN pip install --no-cache-dir ./controller

COPY ui /app/ui
ENV HERMES_TV_UI=/app/ui \
    HERMES_TV_CONFIG=/config/hermes-tv.yaml \
    HERMES_TV_GO2RTC=/config/go2rtc.yaml \
    HERMES_TV_MODUS=docker

EXPOSE 8080
CMD ["uvicorn", "hermes_tv.app:app", "--host", "0.0.0.0", "--port", "8080", "--proxy-headers"]

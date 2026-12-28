FROM python:3.13-alpine
RUN apk add --no-cache ffmpeg ca-certificates tzdata
LABEL org.opencontainers.image.title="IPTV2Plex" org.opencontainers.image.version="26.12.1"
WORKDIR /app
ENV DATA_DIR=/config BIND=0.0.0.0
COPY VERSION CHANGELOG.md preferences.js catalog.json catalog.py streaming.py epg.py icon.svg app.py tuner.py index.html iptv-pruefung.csv ./
EXPOSE 8787
HEALTHCHECK --interval=30s --timeout=4s CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8787/api/channels', timeout=3)"
CMD ["python","-B","app.py"]

# Campus Power Monitor dashboard (laptop, Tailscale or a TH Köln server).
# The collector is NOT in this image: it runs on the Windows lab PC (no Docker allowed there).
FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 TZ=Europe/Berlin
WORKDIR /app
COPY dashboard/requirements.txt dashboard/requirements.txt
RUN pip install -r dashboard/requirements.txt
COPY dashboard/ dashboard/
COPY collector/ collector/
RUN useradd --create-home --uid 1000 its && mkdir -p /state && chown -R its /state /app/dashboard
USER its
EXPOSE 8050
# /data/sciebo = synced sciebo folder (read-only), /analysis = analysis package (read-only), /state = DuckDB, mirror, users
CMD ["python", "dashboard/live.py", "--src", "/data/sciebo", "--analysis", "/analysis", "--db", "/state/its.duckdb", \
     "--mirror", "/state/mirror", "--users", "/state/users.json", "--host", "0.0.0.0", "--port", "8050"]

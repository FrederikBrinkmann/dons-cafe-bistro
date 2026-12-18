# Build-Context ist der REPO-ROOT ("Dons Website"), nicht "server/" —
# siehe docker-compose.yml (context: ..). So kann das Image sowohl den
# Backend-Code als auch die statische Website (index.html, agb.html,
# impressum.html, assets/) enthalten, die server/routes/site.py ausliefert.

FROM python:3.12-slim

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends default-jre-headless \
    && rm -rf /var/lib/apt/lists/*

COPY server/requirements.txt /app/server/requirements.txt
RUN pip install --no-cache-dir -r /app/server/requirements.txt

COPY server/ /app/server/
COPY index.html agb.html impressum.html /app/
COPY assets/ /app/assets/

RUN useradd --system --uid 10001 --home-dir /app app \
    && mkdir -p /app/server/instance \
    && chown -R app:app /app/server/instance
USER app

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD ["python", "-c", "import urllib.request as u; u.urlopen('http://127.0.0.1:8000/ready', timeout=4)"]

CMD ["gunicorn", "server.app:create_app()", "-w", "2", "--preload", "-b", "0.0.0.0:8000"]

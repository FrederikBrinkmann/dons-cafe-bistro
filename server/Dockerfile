# Build-Context ist der REPO-ROOT ("Dons Website"), nicht "server/" —
# siehe docker-compose.yml (context: ..). So kann das Image sowohl den
# Backend-Code als auch die statische Website (index.html, agb.html,
# impressum.html, assets/) enthalten, die server/routes/site.py ausliefert.

FROM python:3.12-slim

WORKDIR /app

COPY server/requirements.txt /app/server/requirements.txt
RUN pip install --no-cache-dir -r /app/server/requirements.txt

COPY server/ /app/server/
COPY index.html agb.html impressum.html /app/
COPY assets/ /app/assets/

EXPOSE 8000

CMD ["gunicorn", "--factory", "server.app:create_app", "-w", "2", "-b", "0.0.0.0:8000"]

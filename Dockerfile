FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=5050 \
    EXAM_NO_BROWSER=1 \
    EXAM_CONFIG_FILE=/app/data/config.json

WORKDIR /app

RUN groupadd --system --gid 10001 exam \
    && useradd --system --uid 10001 --gid exam --home-dir /app --no-create-home exam

COPY requirements.txt ./
RUN pip install --no-cache-dir --upgrade pip \
    && pip install --no-cache-dir -r requirements.txt

COPY --chown=10001:10001 app.py ./
COPY --chown=10001:10001 templates/ ./templates/
COPY --chown=10001:10001 static/ ./static/
COPY --chown=10001:10001 data/questions/ ./data/questions/
COPY --chown=10001:10001 data/operations/ ./data/operations/
COPY --chown=10001:10001 data/materials/ ./data/materials/
COPY --chown=10001:10001 config.json ./data/config.json

RUN mkdir -p \
      /app/data/exams \
      /app/data/uploads \
      /app/data/live \
      /app/data/opened \
      /app/data/backups \
    && chown -R 10001:10001 /app/data

USER 10001:10001

EXPOSE 5050

CMD ["gunicorn", "--bind", "0.0.0.0:5050", "--workers", "1", "--threads", "16", "--timeout", "300", "--access-logfile", "-", "--error-logfile", "-", "app:app"]

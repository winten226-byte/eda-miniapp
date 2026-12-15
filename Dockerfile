FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY . ./

# Не-root користувач для web і bot. /data використовується для SQLite,
# а /app лишається доступним для /seturl (webapp_url.txt).
RUN useradd --create-home --uid 10001 appuser \
    && mkdir -p /data \
    && chown -R appuser:appuser /app /data

USER appuser

ENV SQLITE_PATH=/data/eda.db

EXPOSE 8000

CMD ["python", "app.py", "--no-browser", "--host", "0.0.0.0"]

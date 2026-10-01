FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

COPY requirements.txt .
RUN python -m pip install -r requirements.txt

COPY . .

RUN useradd --create-home --uid 10001 eclipsis \
    && mkdir -p /app/logs \
    && chown eclipsis:eclipsis /app/logs
USER eclipsis

EXPOSE 8000

# models.py creates missing tables (idempotent) before the API starts.
CMD ["sh", "-c", "python models.py && exec python -m uvicorn main:app --host 0.0.0.0 --port 8000"]

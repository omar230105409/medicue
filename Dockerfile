FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

COPY requirements.txt .
RUN pip install -r requirements.txt

COPY alembic.ini .
COPY alembic/ alembic/
COPY db/ db/
COPY app/ app/

RUN useradd --create-home --uid 10001 medicue
USER medicue

EXPOSE 8000

# Bring the schema up to date, then serve. Settings (DATABASE_URL, JWT_SECRET, ...) come from the environment.
CMD ["sh", "-c", "alembic upgrade head && exec uvicorn app.main:app --host 0.0.0.0 --port 8000"]

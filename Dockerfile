FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# The API needs requirements.txt; the worker image is built with REQUIREMENTS=requirements-worker.txt,
# which adds numpy, OpenCV and ONNX Runtime for reading the bottle's photos (computer_vision/).
ARG REQUIREMENTS=requirements.txt
COPY requirements.txt requirements-worker.txt ./
RUN pip install -r ${REQUIREMENTS}

COPY alembic.ini .
COPY alembic/ alembic/
COPY db/ db/
COPY app/ app/
COPY computer_vision/ computer_vision/

RUN useradd --create-home --uid 10001 medicue \
    && mkdir -p /app/var/snapshots \
    && chown -R medicue /app/var
USER medicue

EXPOSE 8000

# Bring the schema up to date, then serve. Settings (DATABASE_URL, JWT_SECRET, ...) come from the environment.
CMD ["sh", "-c", "alembic upgrade head && exec uvicorn app.main:app --host 0.0.0.0 --port 8000"]

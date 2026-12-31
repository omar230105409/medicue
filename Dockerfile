FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# Both the worker and the API read bottle photos: the worker for every one that arrives, the API
# for the camera test screen. So the default includes numpy, OpenCV and ONNX Runtime, which cost
# about 470 MB (800 MB built, against 334 MB without). Build with REQUIREMENTS=requirements.txt
# for the smaller image: the app still starts and every other endpoint works, and the camera test
# answers 503.
ARG REQUIREMENTS=requirements-vision.txt
COPY requirements.txt requirements-vision.txt ./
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

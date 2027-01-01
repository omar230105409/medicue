FROM python:3.12-slim

# MALLOC_TRIM_THRESHOLD_: give memory back to the system once a photo has been read (bytes; the default lets
# this limit grow, so the program would stay as big as it was during the photo).
# MALLOC_ARENA_MAX and OPENBLAS_NUM_THREADS: on a big shared host each extra helper thread costs memory.
ENV PYTHONDONTWRITEBYTECODE=1 \
    MALLOC_ARENA_MAX=2 \
    MALLOC_TRIM_THRESHOLD_=131072 \
    OPENBLAS_NUM_THREADS=1 \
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
# The * takes whichever requirements files exist. requirements-chat.txt (the chatbot) is optional: when
# it's there, everything is installed in one go, so pip stops the build if two versions clash.
COPY requirements*.txt ./
RUN if [ -f requirements-chat.txt ]; then \
        pip install -r "${REQUIREMENTS}" -r requirements-chat.txt; \
    else \
        pip install -r "${REQUIREMENTS}"; \
    fi

# Online the app writes no files: photos go to Supabase (STORAGE_BACKEND=supabase). Only the local backup
# (STORAGE_BACKEND=local) needs a folder it can write to. Heroku ignores USER and runs the image as a user
# of its own, so nothing may depend on this user or on owning a file.
RUN useradd --create-home --uid 10001 medicue \
    && mkdir -p /app/var/snapshots \
    && chown -R medicue /app/var

COPY alembic.ini .
COPY alembic/ alembic/
COPY db/ db/
COPY scripts/ scripts/
COPY computer_vision/ computer_vision/
COPY chatbot/ chatbot/
COPY app/ app/
USER medicue

EXPOSE 8000

# Only serves. The image never changes the database by itself: `python -m scripts.migrate` does that, once
# per release, before the new version starts (Railway: the pre-deploy command; Heroku: `release` in
# heroku.yml; Docker Compose: the `migrate` service). The worker runs this image with `python -m
# app.worker`. This command is for a laptop. A host with a proxy starts its own app from
# app/behind_proxy.py, so login limits count per visitor. Settings (DATABASE_URL, JWT_SECRET, ...) come from
# the environment.
CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000}"]

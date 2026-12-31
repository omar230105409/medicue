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
# The * takes whichever requirements files exist. requirements-chat.txt (the chatbot) is optional: when
# it's there, everything is installed in one go, so pip stops the build if two versions clash.
COPY requirements*.txt ./
RUN if [ -f requirements-chat.txt ]; then \
        pip install -r "${REQUIREMENTS}" -r requirements-chat.txt; \
    else \
        pip install -r "${REQUIREMENTS}"; \
    fi

# Everything the app can write to belongs to this user: photos (STORAGE_BACKEND=local) and the
# chatbot's knowledge base, which its database library opens for writing even just to read it.
RUN useradd --create-home --uid 10001 medicue \
    && mkdir -p /app/var/snapshots \
    && chown -R medicue /app/var

COPY alembic.ini .
COPY alembic/ alembic/
COPY db/ db/
COPY scripts/ scripts/
COPY computer_vision/ computer_vision/
COPY --chown=medicue chatbot/ chatbot/
COPY app/ app/
USER medicue

EXPOSE 8000

# Only serves. The image never changes the database by itself: `python -m scripts.migrate` does that,
# once per release, before the new version starts (Railway: pre-deploy command of the API service;
# Docker Compose: the `migrate` service). The worker runs this image with `python -m app.worker`.
# Hosts such as Railway choose the port with PORT. Behind a proxy that sets X-Real-IP (Railway), also set
# APP_MODULE=app.behind_proxy:app, so login limits count per visitor.
# Settings (DATABASE_URL, JWT_SECRET, ...) come from the environment.
CMD ["sh", "-c", "exec uvicorn ${APP_MODULE:-app.main:app} --host 0.0.0.0 --port ${PORT:-8000}"]

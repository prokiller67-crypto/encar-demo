FROM node:24-alpine AS frontend-build

WORKDIR /build/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build


FROM python:3.12-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

RUN addgroup --system app && adduser --system --ingroup app app

COPY backend/requirements.lock /tmp/backend-requirements.lock
RUN pip install --no-cache-dir --require-hashes -r /tmp/backend-requirements.lock

COPY config.py storage.py storage_sqlite.py storage_postgres.py postgres_connection.py i18n_ru.py /app/
COPY deploy/server/catalog.py /app/deploy/server/catalog.py


FROM runtime AS runner

COPY deploy/server/requirements-runner.lock /tmp/runner-requirements.lock
RUN pip install --no-cache-dir --require-hashes -r /tmp/runner-requirements.lock \
    && mkdir /state && chown app:app /state
COPY refresh.py scraper.py backfill.py gating.py translate.py /app/

USER app
ENTRYPOINT ["python", "/app/refresh.py", "--checkpoint", "/state/refresh.json"]
CMD ["--help"]


FROM runtime AS web

COPY backend/ /app/backend/
COPY --from=frontend-build /build/frontend/dist /app/frontend/dist

USER app
EXPOSE 8000

CMD ["python", "-m", "backend.run"]

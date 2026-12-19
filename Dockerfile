FROM node:24.15.0-bookworm-slim AS ui
WORKDIR /ui
COPY frontend/package*.json ./
RUN --mount=type=cache,target=/root/.npm npm ci --ignore-scripts --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

FROM python:3.13-slim-bookworm
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONPATH=/app/backend:/app/deploy
WORKDIR /app
COPY requirements*.txt ./
RUN --mount=type=cache,target=/root/.cache/pip \
    python -m pip install --retries 4 --timeout 90 -r requirements-deploy.txt && python -m pip check
RUN groupadd -g 10001 workspace && useradd -u 10001 -g workspace --no-create-home workspace \
    && ln -sf /instance/machine-id /etc/machine-id
COPY --from=ui /ui/dist/ /app/static/
COPY backend/ /app/backend/
COPY deploy/ /app/deploy/
COPY LICENSE /app/
WORKDIR /app/backend
USER 10001:10001
ENTRYPOINT ["python", "/app/deploy/entry.py"]
CMD ["web"]

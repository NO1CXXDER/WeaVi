FROM node:22-bookworm-slim AS codex
RUN --mount=type=secret,id=build_ca \
    if [ -f /run/secrets/build_ca ]; then export NODE_EXTRA_CA_CERTS=/run/secrets/build_ca; fi && \
    npm install -g @openai/codex@0.172.0
RUN codex --version

FROM python:3.12-slim-bookworm
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 LOGICMAP_DATA_DIR=/data
COPY requirements.txt .
RUN --mount=type=secret,id=build_ca \
    if [ -f /run/secrets/build_ca ]; then export PIP_CERT=/run/secrets/build_ca; fi && \
    pip install --no-cache-dir -r requirements.txt
COPY --from=codex /usr/local/bin/node /usr/local/bin/node
COPY --from=codex /usr/local/lib/node_modules/@openai/codex /opt/codex
RUN ln -s /opt/codex/bin/codex.js /usr/local/bin/codex && codex --version && \
    useradd --create-home --uid 10001 logicmap && \
    install -d -o logicmap -g logicmap /data /home/logicmap/.codex
COPY --chmod=u=rwX,go=rX logicmap/*.py logicmap/*.json ./logicmap/
COPY --chmod=u=rwX,go=rX logicmap/web/ ./logicmap/web/
USER logicmap
CMD ["uvicorn", "logicmap.api:app", "--host", "0.0.0.0", "--port", "8765"]

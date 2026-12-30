FROM node:22-bookworm-slim@sha256:c88745c2d38bc82ba20d2bdfdb18423b1d2b8968dbcfc6dbae140044ed14b31e AS web
WORKDIR /web
COPY frontend/package*.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

FROM python:3.12-slim-bookworm@sha256:632b142d1919e68b62ff253ce73cec78dc0ea7ae7809f096f50e36311ac3d0b2 AS backend
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 UV_LINK_MODE=copy
WORKDIR /opt/mopian
COPY pyproject.toml uv.lock ./
RUN pip install --no-cache-dir uv==0.11.26 && uv sync --frozen --no-dev --no-cache

FROM python:3.12-slim-bookworm@sha256:632b142d1919e68b62ff253ce73cec78dc0ea7ae7809f096f50e36311ac3d0b2
WORKDIR /opt/mopian
ENV PATH="/opt/mopian/.venv/bin:$PATH" PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 \
    PYTHON_DOTENV_DISABLED=1 \
    OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1
RUN apt-get update && apt-get install -y --no-install-recommends libgomp1 libstdc++6 ca-certificates \
    && rm -rf /var/lib/apt/lists/* && useradd -m -u 10001 mopian \
    && install -d -o mopian -g mopian runtime /bootstrap-keys
COPY --from=backend /opt/mopian/.venv ./.venv
COPY --from=web /web/dist ./frontend/dist
COPY app/ app/
COPY assets/ assets/
COPY configs/ configs/
COPY knowledge/ knowledge/
COPY scripts/ scripts/
COPY resources.json ./
USER mopian
RUN python -m scripts.restore_resources && python -c "import onnxruntime, langchain, langgraph.graph, pymysql, redis, app.mcp_server"
EXPOSE 8126
CMD ["python", "-m", "app.launch", "--container"]

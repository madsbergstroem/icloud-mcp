FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016
ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /app
COPY pyproject.toml README.md requirements.lock ./
COPY src ./src
RUN pip install --require-hashes -r requirements.lock && pip install --no-deps ".[passkey]"
RUN useradd --system --uid 10001 app && mkdir /data && chown app /data
USER app
ENV DATA_DIR=/data MCP_HOST=0.0.0.0 BRIDGE_HOST=0.0.0.0 MCP_PORT=8000
VOLUME /data
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8000/healthz')" || exit 1
CMD ["python", "-m", "icloud_mcp"]

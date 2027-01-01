# One image for the Python MCP servers; the command picks the server:
#   docker build -f mcp/python/Dockerfile -t inferedge-mcp-py:local mcp
#   docker run ... inferedge-mcp-py:local python -m bench_mcp      (or -m inferedge_mcp)
FROM python:3.12.16-slim
WORKDIR /app
COPY python/pyproject.toml ./
COPY python/mcpguard ./mcpguard
COPY python/mcpserve ./mcpserve
COPY python/bench_mcp ./bench_mcp
COPY python/inferedge_mcp ./inferedge_mcp
RUN pip install --no-cache-dir . && rm -rf /root/.cache
COPY permissions.yaml /etc/mcp/permissions.yaml
ENV PERMISSIONS_FILE=/etc/mcp/permissions.yaml PYTHONUNBUFFERED=1
USER 65532:65532
CMD ["python", "-m", "bench_mcp"]

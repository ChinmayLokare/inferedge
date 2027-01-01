# Autopilot (design.md section 8). Build from the repo root, so k8s-mcp's
# limits (which the fix menu's ranges must fit inside) come along:
#   docker build -f autopilot/Dockerfile -t inferedge-autopilot:local .
FROM python:3.12.16-slim
WORKDIR /app
COPY autopilot/pyproject.toml ./
COPY autopilot/autopilot ./autopilot
RUN pip install --no-cache-dir . && rm -rf /root/.cache
COPY mcp/go/k8s-mcp/limits.yaml /etc/autopilot/k8s-limits.yaml
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 AUTOPILOT_K8S_LIMITS=/etc/autopilot/k8s-limits.yaml
USER 65532:65532
CMD ["python", "-m", "autopilot", "serve"]

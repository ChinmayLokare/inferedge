# One image per Go MCP server. Build from the mcp/ folder:
#   docker build -f mcp/go/Dockerfile --build-arg SERVER=prometheus-mcp -t inferedge-prometheus-mcp:local mcp
FROM golang:1.27-alpine AS builder
ARG SERVER
WORKDIR /src
COPY go/go.mod go/go.sum ./
RUN go mod download
COPY go/ ./
RUN test -n "$SERVER" && CGO_ENABLED=0 GOOS=linux go build -trimpath -o /out/server ./$SERVER

FROM alpine:3.25.1
# The permission table ships in the image; the cluster may mount a newer one.
COPY permissions.yaml /etc/mcp/permissions.yaml
COPY --from=builder /out/server /usr/local/bin/server
ENV PERMISSIONS_FILE=/etc/mcp/permissions.yaml
# No root: the server only reads config and appends to its audit log.
USER 65532:65532
ENTRYPOINT ["/usr/local/bin/server"]

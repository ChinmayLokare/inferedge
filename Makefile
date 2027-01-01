# Common tasks. Run `make help` for the list.
# Works with GNU make on Linux (CI) and on Windows with Git Bash's sh.

ifeq ($(OS),Windows_NT)
PY := .venv/Scripts/python
EXE := .exe
else
PY := .venv/bin/python
EXE :=
endif
GOBIN := $(shell go env GOPATH)/bin

CLUSTER := inferedge
GO_MODULES := gateway mcp/go
GO_TEST_FLAGS ?= -count=1   # CI adds -race (needs cgo, usually missing on Windows)
TORCH_INDEX := --index-strategy unsafe-best-match --extra-index-url https://download.pytorch.org/whl/cpu

.PHONY: help dev deploy-argo deploy-helm autopilot-deploy api-keys mcp-tokens staging mcp-images mcp-deploy mcp-kill mcp-unkill test-permissions model model-embed parity proto up down images cluster deploy keda argo smoke lint fmt typecheck test test-go test-py test-rules check bench

help: ## List targets
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | sed 's/:.*## /\t/'

dev: ## Create .venv (Python 3.12) with worker, test, bench, model-tool and Python MCP server dependencies
	uv venv -p 3.12 --allow-existing .venv
	uv pip install -p .venv -r worker/requirements-dev.txt -r bench/requirements.txt -r model/requirements.txt -e mcp/python -e autopilot $(TORCH_INDEX)

model: ## Export MiniLM and the reranker to ONNX (parity gates), fetch the LLM GGUF, check registry checksums
	$(PY) model/export_onnx.py
	$(PY) model/verify_parity.py
	$(PY) model/export_reranker.py
	$(PY) model/verify_reranker_parity.py
	$(PY) model/fetch_llm.py smollm2-360m-instruct-q8
	$(PY) model/registry_tool.py check

parity: ## Run only the parity gate against the existing ONNX file
	$(PY) model/verify_parity.py

proto: ## Regenerate gRPC code from proto/ (needs protoc-gen-go v1.36.12 and protoc-gen-go-grpc v1.6.2 in GOPATH/bin)
	$(PY) -m grpc_tools.protoc -I proto/inferedge/v1 --python_out=worker --pyi_out=worker --grpc_python_out=worker worker.proto
	$(PY) -m grpc_tools.protoc -I proto --plugin=protoc-gen-go=$(GOBIN)/protoc-gen-go$(EXE) --plugin=protoc-gen-go-grpc=$(GOBIN)/protoc-gen-go-grpc$(EXE) --go_out=gateway --go_opt=module=github.com/ChinmayLokare/inferedge/gateway --go-grpc_out=gateway --go-grpc_opt=module=github.com/ChinmayLokare/inferedge/gateway inferedge/v1/worker.proto

api-keys: ## Make API keys for every tenant in charts/inferedge/files/tenants.yaml into git-ignored secrets/ (keeps existing keys)
	$(PY) scripts/api_keys.py

up: api-keys ## Start the local stack with Docker Compose (needs `make model` first)
	docker compose up -d --build

down: ## Stop the Docker Compose stack
	docker compose down

images: ## Build the images the Kubernetes manifests expect (needs `make model` first)
	docker build -t inferedge-gateway:local gateway
	docker build -t inferedge-worker:local -f worker/Dockerfile .

cluster: ## Create the local k3d cluster (k3s; Traefik ingress on localhost:8088; stop the compose stack first)
	k3d cluster list $(CLUSTER) >/dev/null 2>&1 || k3d cluster create $(CLUSTER) --servers 1 --agents 0 --api-port 127.0.0.1:6550 -p "8088:80@loadbalancer" --k3s-arg "--disable=metrics-server@server:0" --wait

# Production on k3d. When Argo CD manages it (the Application `inferedge`
# exists), Argo CD owns the objects: this target only imports the images,
# writes the key Secret, re-applies the Application from git (so it follows
# main) and restarts the pods so they pick up images rebuilt under the same
# tag. Helm is used only on a cluster without Argo CD, with the same laptop
# profile Argo CD uses. Running Helm next to Argo CD would fight it: other
# values, a second worker next to the Rollout (M4 Problem 1).
deploy: images ## Deploy to the local k3d cluster: via Argo CD when it manages production, else Helm with values-k3d.yaml
	@test "$$(kubectl config current-context)" = "k3d-$(CLUSTER)" || { echo "Refusing: kubectl context is not k3d-$(CLUSTER) (run make cluster)"; exit 2; }
	k3d image import inferedge-gateway:local inferedge-worker:local -c $(CLUSTER)
	$(PY) scripts/api_keys.py
	kubectl create namespace inferedge --dry-run=client -o yaml | kubectl apply -f -
	kubectl create secret generic gateway-api-keys -n inferedge --from-file=api_keys.yaml=secrets/api_keys.yaml --dry-run=client -o yaml | kubectl apply -f -
	@if kubectl get application inferedge -n argocd >/dev/null 2>&1; then $(MAKE) --no-print-directory deploy-argo; else $(MAKE) --no-print-directory deploy-helm; fi

deploy-argo: # (called by deploy) Argo CD path: Application from git, hard refresh, restarts
	kubectl apply -f deploy/argo/project.yaml -f deploy/argo/inferedge-app.yaml
	kubectl annotate application inferedge -n argocd argocd.argoproj.io/refresh=hard --overwrite
	kubectl rollout restart -n inferedge deploy/gateway
	$(PY) scripts/restart_worker.py
	kubectl rollout status -n inferedge deploy/gateway --timeout=300s

deploy-helm: # (called by deploy) no Argo CD: Helm with the laptop profile
	helm upgrade --install inferedge charts/inferedge -n inferedge --create-namespace -f charts/inferedge/values-k3d.yaml --wait --timeout 10m $(HELM_ARGS)
	kubectl rollout restart -n inferedge deploy/gateway

K3D_ONLY = @test "$$(kubectl config current-context)" = "k3d-$(CLUSTER)" || { echo "Refusing: kubectl context is not k3d-$(CLUSTER)"; exit 2; }

staging: ## Staging copy in inferedge-staging (Helm, not Argo CD: k8s-mcp changes it); images tagged :staging
	$(K3D_ONLY)
	docker build -t inferedge-gateway:staging gateway
	docker build -t inferedge-worker:staging -f worker/Dockerfile .
	k3d image import inferedge-gateway:staging inferedge-worker:staging -c $(CLUSTER)
	$(PY) scripts/api_keys.py
	kubectl create namespace inferedge-staging --dry-run=client -o yaml | kubectl apply -f -
	kubectl create secret generic gateway-api-keys -n inferedge-staging --from-file=api_keys.yaml=secrets/api_keys.yaml --dry-run=client -o yaml | kubectl apply -f -
	helm upgrade --install inferedge-staging charts/inferedge -n inferedge-staging -f charts/inferedge/values-staging.yaml --wait --timeout 10m
	kubectl rollout restart -n inferedge-staging deploy/worker deploy/gateway
	kubectl rollout status -n inferedge-staging deploy/worker --timeout=300s

mcp-tokens: ## A token per MCP role into git-ignored secrets/ (keeps existing tokens)
	$(PY) scripts/mcp_tokens.py

mcp-images: ## Build the MCP server images
	docker build -f mcp/go/Dockerfile --build-arg SERVER=prometheus-mcp -t inferedge-prometheus-mcp:local mcp
	docker build -f mcp/go/Dockerfile --build-arg SERVER=k8s-mcp -t inferedge-k8s-mcp:local mcp
	docker build -f mcp/python/Dockerfile -t inferedge-mcp-py:local mcp

mcp-deploy: mcp-images ## MCP servers in the autopilot namespace (k3d only); Secrets made from secrets/
	$(K3D_ONLY)
	k3d image import inferedge-prometheus-mcp:local inferedge-k8s-mcp:local inferedge-mcp-py:local -c $(CLUSTER)
	$(PY) scripts/api_keys.py
	$(PY) scripts/mcp_tokens.py
	kubectl create namespace autopilot --dry-run=client -o yaml | kubectl apply -f -
	kubectl create secret generic mcp-tokens -n autopilot --from-file=mcp_tokens.yaml=secrets/mcp_tokens.yaml --dry-run=client -o yaml | kubectl apply -f -
	kubectl create secret generic bench-mcp-key -n autopilot --from-literal=key="$$(grep '^INFEREDGE_API_KEY_BENCH=' secrets/api_keys.env | cut -d= -f2-)" --dry-run=client -o yaml | kubectl apply -f -
	kubectl create secret generic inferedge-mcp-key -n autopilot --from-literal=key="$$(grep '^INFEREDGE_API_KEY_INFEREDGE_MCP=' secrets/api_keys.env | cut -d= -f2-)" --dry-run=client -o yaml | kubectl apply -f -
	helm upgrade --install mcp charts/mcp -n autopilot --wait --timeout 5m $(HELM_ARGS)
	kubectl rollout restart -n autopilot deploy/prometheus-mcp deploy/k8s-mcp deploy/bench-mcp deploy/inferedge-mcp

mcp-kill: ## Emergency: every MCP write tool refuses at once (kill switch off); undo with make mcp-unkill
	$(K3D_ONLY)
	kubectl patch configmap mcp-kill-switch -n autopilot --type merge -p '{"data":{"writes_enabled":"false"}}'

# Helm doesn't undo mcp-kill: the chart's value is "true" in both the old and
# the new release, so Helm sees no change to apply (M3 Problem 8).
mcp-unkill: ## Turn MCP write tools back on after make mcp-kill
	$(K3D_ONLY)
	kubectl patch configmap mcp-kill-switch -n autopilot --type merge -p '{"data":{"writes_enabled":"true"}}'

autopilot-deploy: ## Autopilot and its Postgres in the autopilot namespace (k3d only); Secret from secrets/ (add secrets/anthropic_api_key and secrets/github_token for live runs)
	$(K3D_ONLY)
	docker build -f autopilot/Dockerfile -t inferedge-autopilot:local .
	k3d image import inferedge-autopilot:local -c $(CLUSTER)
	$(PY) scripts/mcp_tokens.py
	kubectl create namespace autopilot --dry-run=client -o yaml | kubectl apply -f -
	$(PY) scripts/autopilot_secret.py | kubectl apply -f -
	helm upgrade --install autopilot charts/autopilot -n autopilot --wait --timeout 5m $(HELM_ARGS)
	kubectl rollout restart -n autopilot deploy/autopilot

KEDA_VERSION := 2.21.2
keda: ## Install KEDA (pinned) on the local k3d cluster; then make deploy HELM_ARGS="--set keda.enabled=true"
	@test "$$(kubectl config current-context)" = "k3d-$(CLUSTER)" || { echo "Refusing: kubectl context is not k3d-$(CLUSTER)"; exit 2; }
	helm repo add kedacore https://kedacore.github.io/charts --force-update
	helm upgrade --install keda kedacore/keda --version $(KEDA_VERSION) -n keda --create-namespace --wait --timeout 10m --set webhooks.enabled=false

ARGO_CD_VERSION := v3.6.7
ARGO_ROLLOUTS_VERSION := v1.11.0
argo: ## Install Argo Rollouts and Argo CD (core mode, pinned) on k3d, then the inferedge Application
	@test "$$(kubectl config current-context)" = "k3d-$(CLUSTER)" || { echo "Refusing: kubectl context is not k3d-$(CLUSTER)"; exit 2; }
	kubectl create namespace argo-rollouts --dry-run=client -o yaml | kubectl apply -f -
	kubectl apply --server-side -n argo-rollouts -f https://github.com/argoproj/argo-rollouts/releases/download/$(ARGO_ROLLOUTS_VERSION)/install.yaml
	kubectl create namespace argocd --dry-run=client -o yaml | kubectl apply -f -
	kubectl apply --server-side -n argocd -f https://raw.githubusercontent.com/argoproj/argo-cd/$(ARGO_CD_VERSION)/manifests/core-install.yaml
	kubectl rollout status -n argocd statefulset/argocd-application-controller --timeout=300s
	kubectl apply -f deploy/argo/project.yaml -f deploy/argo/inferedge-app.yaml

K6_IMAGE := grafana/k6:2.4.0
SMOKE_URL ?= http://localhost:$${GATEWAY_PORT:-8080}
smoke: ## k6 smoke load test against the running Compose stack (thresholds: p95 < 200 ms, < 1% failed)
	docker run --rm -i --network host -e BASE_URL="$(SMOKE_URL)" -e API_KEY="$$(grep '^INFEREDGE_API_KEY_SMOKE=' secrets/api_keys.env | cut -d= -f2-)" $(K6_IMAGE) run - < bench/k6/smoke.js

model-embed: ## Export only the ONNX models the worker image needs (MiniLM, reranker) with their parity gates (CI)
	$(PY) model/export_onnx.py
	$(PY) model/verify_parity.py
	$(PY) model/export_reranker.py
	$(PY) model/verify_reranker_parity.py

lint: ## Lint and format-check Go and Python
	for d in $(GO_MODULES); do (cd $$d && test -z "$$(gofmt -l .)" || { gofmt -l .; echo "gofmt: files above in $$d need formatting"; exit 1; }) || exit 1; done
	for d in $(GO_MODULES); do (cd $$d && go vet ./... && golangci-lint run) || exit 1; done
	$(PY) -m ruff check .
	$(PY) -m ruff format --check .

fmt: ## Format Go and Python in place
	for d in $(GO_MODULES); do (cd $$d && gofmt -w .); done
	$(PY) -m ruff format .
	$(PY) -m ruff check --fix .

typecheck: ## Type check Python with Pyright (Go is checked by the compiler and go vet)
	$(PY) -m pyright

test-go: ## Go tests for the gateway and mcp/go (Redis tests skip if Redis isn't on localhost:6379)
	for d in $(GO_MODULES); do (cd $$d && go test $(GO_TEST_FLAGS) ./...) || exit 1; done

test-py: ## Python tests
	$(PY) -m pytest

test-rules: ## promtool tests for the SLO rules (needs Docker)
	docker run --rm -v "$(CURDIR)/prometheus/rules:/rules:ro" --entrypoint promtool prom/prometheus:v3.17.0 check rules /rules/slo.yml
	docker run --rm -v "$(CURDIR)/prometheus/rules:/rules:ro" -w /rules --entrypoint promtool prom/prometheus:v3.17.0 test rules slo_test.yml

test: test-go test-py ## All tests

# The M3 gate (design.md 15): every write outside staging is refused by the
# MCP servers and by Kubernetes RBAC. Server level: the guard's shared cases
# (Go and Python), k8s-mcp's namespace and range tests, the RBAC-vs-limits
# check. Cluster level (REQUIRE_CLUSTER=1: a missing cluster fails instead of
# skipping): the RBAC matrix and real dry-run requests, the NetworkPolicies,
# and the deployed servers end to end (including the kill switch).
test-permissions: ## M3 gate: writes outside staging refused by the servers and by RBAC (needs k3d, make staging and make mcp-deploy)
	cd mcp/go && go test -count=1 -v -run 'TestSharedCases|TestNoWriteOutsideStaging|TestPatchConfig|TestScaleRange|TestRBACForbiddenIsARefusal|TestRBACMatchesLimits|TestOverMCP|TestParseLimitsGuardsTheBoundary' ./guard/ ./k8s-mcp/ | grep -E '^(--- |ok|FAIL|PASS)'
	$(PY) -m pytest -q mcp/python/tests/test_guard.py
	REQUIRE_CLUSTER=1 $(PY) -m pytest -q -s tests/permissions

check: lint typecheck test ## Everything CI runs

bench: ## Benchmark against local Kubernetes (needs: kubectl port-forward -n inferedge svc/prometheus 9091:9090)
	$(PY) bench/benchmark.py

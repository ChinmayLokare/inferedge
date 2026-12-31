# ADR-0012: Kubernetes on k3d, deployed with a Helm chart

**Status:** Accepted (2026-12-30, M2 step 8)

## Context

- Docker Desktop's Kubernetes (kubeadm control plane plus ingress-nginx) left the 7.9 GB laptop with 20 to 150 MB free and its VM at about 3.8 GB with only the v1 stack (M1 Problem 15), so benchmarks moved to Docker Compose (ADR-0010).
- M2 needs Kubernetes again for KEDA (step 9) and canary rollouts (step 10), and the design called for a Helm chart and an ingress to replace the retired ingress-nginx (open question 7).

## Decision

- **k3d** (k3s in Docker) for the local cluster: `make cluster` creates a one-node cluster with the API on 127.0.0.1:6550 (the default `host.docker.internal` address didn't answer on this Windows machine) and metrics-server switched off.
- **Traefik**, which ships with k3s, is the ingress (open question 7). It has no request-body limit of its own, so the gateway's `MAX_BODY_BYTES` answers every oversized body with its JSON error.
- **Helm chart `charts/inferedge`** replaces `deploy/k8s/`: every setting in `values.yaml` (`config` becomes the `inferedge-config` ConfigMap), the SLO rules shipped from `prometheus/rules/gen_slo_rules.py`, the LLM's GGUF fetched and sha256-checked by an init container. `make deploy` imports the images and runs `helm upgrade --install`, and refuses any context other than `k3d-inferedge`.
- Benchmarks stay on Compose (ADR-0010); the cluster is for Kubernetes-only behaviour.

## Consequences

- Measured 2026-12-30: the k3d node container used 1.51 GiB with the whole M2 stack deployed (gateway, worker with two models, Redis, Prometheus, Jaeger, llama.cpp), against about 3.8 GB for Docker Desktop's Kubernetes with the v1 stack. Free host memory still fell to about 100 MB, so heavy add-ons are installed only in the steps that need them, and the chart can switch off the LLM and Jaeger (`llm.enabled`).
- The ingress listens on localhost:8088 (8080 is taken on this machine); requests need the `inferedge.local` host name.
- `deploy/k8s/` was removed on 2026-12-31, after M2 was merged; the chart is the only Kubernetes deployment.

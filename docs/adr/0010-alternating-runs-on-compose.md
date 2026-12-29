# ADR-0010: Compare builds in alternating runs, on Docker Compose

**Status:** Accepted (2026-12-29, M1)

## Context

- Runs taken at different times weren't comparable on this laptop: step 3's first runs looked 40% slower than step 1 until both were re-run in turn, and the difference was free memory (M1 Problem 8).
- With the Kubernetes control plane and ingress running, the 7.9 GB laptop had 20 to 150 MB free and paged up to 55,000 pages/s. Three capacity sweeps of the same code gave 15.0, 19.9 and 24.9 RPS, and `make check` took over 10 minutes (M1 Problems 13 and 15).
- The four InferEdge containers together need about 260 MB.

## Decision

- **Alternate builds:** a before-and-after comparison deploys tagged images in turn (A, B, A, B, …; or more arms), 3 runs each, in one session (`bench/ab_compose.sh`). `BENCH_DEPLOYED_COMMIT` names the deployed commit in the run folder.
- **Benchmark on Docker Compose,** with the same images and the same CPU and memory limits as the Kubernetes manifests (`BENCH_PLATFORM=compose`). Kubernetes stays the deployment target (`make deploy`); it is switched off in Docker Desktop while benchmarking, and `%USERPROFILE%\.wslconfig` caps the VM at 3 GB.
- **Record the machine:** every run's `machine.txt` has free host memory and paging at its start and end.
- A milestone gate rebuilds the previous milestone's images from its commit and runs them in the same session as the new build, instead of comparing with an old report.
- ADR-0009 still applies: 3 runs, median and range, error rate next to latency.

## Consequences

- Compose numbers have no ingress or kube-proxy in the path, so they don't compare with Kubernetes reports such as `baseline-v1.md`; only runs in the same session compare.
- A two-arm comparison costs about 26 minutes, three arms about 40.
- Kubernetes-only behaviour (ingress body size, the Jaeger and Prometheus manifests) is checked by smoke tests when the cluster is on, not by the benchmark.

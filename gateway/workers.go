package main

// Worker replicas (M2 step 9). With several worker pods, two things must
// follow the number of ready workers:
//
//  1. Where calls go. The gRPC client dials dns:///<headless service> with
//     round_robin, so it opens one connection per pod (grpcclient.go). The
//     worker closes connections after GRPC_MAX_CONNECTION_AGE_MS, so the
//     client re-resolves and finds pods that KEDA added.
//  2. How much the gateway admits. The interactive limit is per worker
//     (Little's law for one worker's capacity), so with N ready workers the
//     gate allows N times as much. A headless Service lists only ready pods.
//
// WORKER_REPLICAS_DNS names the headless service; unset (Compose, tests)
// keeps the single-worker limit.

import (
	"context"
	"fmt"
	"net"
	"os"
	"time"
)

type lookupFunc func(ctx context.Context, host string) ([]string, error)

// setWorkerCount sets the interactive limit for n ready workers (at least 1,
// so a DNS gap never closes the gateway: the worker call itself then fails).
func setWorkerCount(n int) {
	n = max(n, 1)
	limit := perWorkerInteractiveLimit * int64(n)
	g := gates[laneInteractive]
	if g.limit.Swap(limit) != limit {
		fmt.Printf("admission: %d ready workers, interactive limit %d\n", n, limit)
	}
	admissionLimit.WithLabelValues(laneInteractive).Set(float64(limit))
	workersReady.Set(float64(n))
}

// refreshWorkerCount looks the service up once. On a lookup error it keeps
// the current limit.
func refreshWorkerCount(ctx context.Context, lookup lookupFunc, host string) {
	ctx, cancel := context.WithTimeout(ctx, 2*time.Second)
	defer cancel()
	addrs, err := lookup(ctx, host)
	if err != nil {
		return
	}
	setWorkerCount(len(addrs))
}

// watchWorkers refreshes the worker count every interval until ctx ends.
func watchWorkers(ctx context.Context, lookup lookupFunc, host string, interval time.Duration) {
	refreshWorkerCount(ctx, lookup, host)
	ticker := time.NewTicker(interval)
	defer ticker.Stop()
	for {
		select {
		case <-ctx.Done():
			return
		case <-ticker.C:
			refreshWorkerCount(ctx, lookup, host)
		}
	}
}

// startWorkerWatcher starts watchWorkers when WORKER_REPLICAS_DNS is set.
func startWorkerWatcher(ctx context.Context) {
	host := os.Getenv("WORKER_REPLICAS_DNS")
	if host == "" {
		return
	}
	interval := time.Duration(envInt("WORKER_REFRESH_MS", 5000)) * time.Millisecond
	fmt.Printf("admission: watching %s for ready workers every %s\n", host, interval)
	go watchWorkers(ctx, net.DefaultResolver.LookupHost, host, interval)
}

package main

// Admission (design.md section 7.2). The gateway lets at most `limit` texts
// be in flight to the worker at once. Above that it answers 503 overloaded
// at once instead of queueing work that would miss its deadline (M1
// Problem 12).
//
// The limit comes from Little's law: in-flight = throughput x latency.
// INTERACTIVE_CAPACITY_RPS is the sustainable throughput measured by
// bench/sweep.py; ADMISSION_LATENCY_TARGET_MS is how long an admitted
// request may take. ADMISSION_LIMIT overrides the result (tests, tuning).
//
// Only texts that missed the cache count: hits never reach the worker.

import (
	"encoding/json"
	"fmt"
	"math"
	"net/http"
	"os"
	"strconv"
	"sync/atomic"
)

const (
	defaultCapacityRPS     = 30.0 // replaced by the sweep result in the ConfigMap
	defaultLatencyTargetMS = 100  // average-latency budget: half the 200 ms p99 SLO (M2 Problem 3)
	// Bulk has a 30 s deadline and yields to interactive in the worker, so
	// its limit only bounds memory and queue length, not latency.
	defaultBulkAdmissionLimit = 64
)

type admissionGate struct {
	lane     string
	limit    atomic.Int64 // changed at run time by the worker watcher (workers.go)
	inFlight atomic.Int64
}

func newGate(lane string, limit int64) *admissionGate {
	g := &admissionGate{lane: lane}
	g.limit.Store(limit)
	return g
}

var gates = map[string]*admissionGate{
	laneInteractive: newGate(laneInteractive, 1),
	laneBulk:        newGate(laneBulk, defaultBulkAdmissionLimit),
	laneGenerate:    newGate(laneGenerate, defaultGenerateAdmission),
}

// perWorkerInteractiveLimit is the interactive limit for one worker. With
// WORKER_REPLICAS_DNS set, the gate's limit is this times the ready workers.
var perWorkerInteractiveLimit int64 = 1

// littlesLaw returns ceil(rps x target), at least 1.
func littlesLaw(rps float64, targetMS int) int64 {
	return max(1, int64(math.Ceil(rps*float64(targetMS)/1000)))
}

func initAdmission() {
	rps := defaultCapacityRPS
	if value := os.Getenv("INTERACTIVE_CAPACITY_RPS"); value != "" {
		if parsed, err := strconv.ParseFloat(value, 64); err == nil && parsed > 0 {
			rps = parsed
		}
	}
	target := envInt("ADMISSION_LATENCY_TARGET_MS", defaultLatencyTargetMS)
	limit := littlesLaw(rps, target)
	if override := envInt("ADMISSION_LIMIT", 0); override > 0 {
		limit = int64(override)
	}

	bulk := int64(envInt("BULK_ADMISSION_LIMIT", defaultBulkAdmissionLimit))

	generate := int64(envInt("GENERATE_ADMISSION_LIMIT", defaultGenerateAdmission))

	perWorkerInteractiveLimit = limit
	gates = map[string]*admissionGate{
		laneInteractive: newGate(laneInteractive, limit),
		laneBulk:        newGate(laneBulk, bulk),
		laneGenerate:    newGate(laneGenerate, generate),
	}
	for name, g := range gates {
		admissionLimit.WithLabelValues(name).Set(float64(g.limit.Load()))
	}
	fmt.Printf("admission: interactive limit %d texts in flight (%.1f RPS x %d ms), bulk limit %d\n",
		limit, rps, target, bulk)
}

// tryAcquire admits n texts if they fit under the limit. A request larger
// than the whole limit is admitted only when nothing else is in flight, so
// a 64-text request can't be locked out forever by a smaller limit.
func (g *admissionGate) tryAcquire(n int64) bool {
	for {
		current := g.inFlight.Load()
		if current > 0 && current+n > g.limit.Load() {
			return false
		}
		if g.inFlight.CompareAndSwap(current, current+n) {
			inFlightTexts.WithLabelValues(g.lane).Set(float64(current + n))
			return true
		}
	}
}

func (g *admissionGate) release(n int64) {
	inFlightTexts.WithLabelValues(g.lane).Set(float64(g.inFlight.Add(-n)))
}

// tryAcquireAdmission counts the texts as offered load, then admits or rejects.
func tryAcquireAdmission(lane string, n int) bool {
	offeredTexts.WithLabelValues(lane).Add(float64(n))
	return gates[lane].tryAcquire(int64(n))
}

func releaseAdmission(lane string, n int) { gates[lane].release(int64(n)) }

// rejectCapacity counts a capacity rejection and returns the 503 for it.
func rejectCapacity(lane string) *apiError {
	admissionRejectedTotal.Inc() // v1 metric, kept for baseline queries
	admissionRejectedByReason.WithLabelValues(lane, "capacity").Inc()
	return &apiError{http.StatusServiceUnavailable, "overloaded", "server is busy"}
}

func writeJSON(w http.ResponseWriter, status int, data any) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(status)

	_ = json.NewEncoder(w).Encode(data)
}

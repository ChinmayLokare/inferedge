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
	defaultLatencyTargetMS = 200  // interactive latency SLO, design.md section 7.10
)

type admissionGate struct {
	limit    int64
	inFlight atomic.Int64
}

var gate = &admissionGate{limit: 1}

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

	gate = &admissionGate{limit: limit}
	admissionLimit.WithLabelValues(lane).Set(float64(limit))
	fmt.Printf("admission: %s lane limit %d texts in flight (%.1f RPS x %d ms)\n", lane, limit, rps, target)
}

// tryAcquire admits n texts if they fit under the limit. A request larger
// than the whole limit is admitted only when nothing else is in flight, so
// a 64-text request can't be locked out forever by a smaller limit.
func (g *admissionGate) tryAcquire(n int64) bool {
	for {
		current := g.inFlight.Load()
		if current > 0 && current+n > g.limit {
			return false
		}
		if g.inFlight.CompareAndSwap(current, current+n) {
			inFlightTexts.WithLabelValues(lane).Set(float64(current + n))
			return true
		}
	}
}

func (g *admissionGate) release(n int64) {
	inFlightTexts.WithLabelValues(lane).Set(float64(g.inFlight.Add(-n)))
}

func tryAcquireAdmission(n int) bool { return gate.tryAcquire(int64(n)) }

func releaseAdmission(n int) { gate.release(int64(n)) }

// rejectCapacity counts a capacity rejection and returns the 503 for it.
func rejectCapacity() *apiError {
	admissionRejectedTotal.Inc() // v1 metric, kept for baseline queries
	admissionRejectedByReason.WithLabelValues(lane, "capacity").Inc()
	return &apiError{http.StatusServiceUnavailable, "overloaded", "server is busy"}
}

func writeJSON(w http.ResponseWriter, status int, data any) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(status)

	_ = json.NewEncoder(w).Encode(data)
}

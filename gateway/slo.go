package main

// SLI metrics for the SLO rules in prometheus/rules/slo.yml (design.md
// section 7.10): request duration and request count by lane and outcome.
//
// outcome: ok (200), rejected (503 overloaded), deadline (503
// deadline_exceeded), invalid (other 4xx), error (other 5xx). The latency
// SLO counts only admitted, successful requests (outcome="ok"); the
// availability SLO counts every 5xx, rejections included.

import (
	"net/http"
	"strconv"
	"time"

	"github.com/prometheus/client_golang/prometheus"
)

var (
	requestDuration = prometheus.NewHistogramVec(
		prometheus.HistogramOpts{
			Name: "inferedge_request_duration_seconds",
			Help: "Embedding request duration by lane and outcome",
			// 0.2 s is the interactive latency SLO threshold.
			Buckets: []float64{0.01, 0.025, 0.05, 0.1, 0.2, 0.3, 0.5, 1, 2.5, 5, 10, 30},
		},
		[]string{"lane", "outcome"},
	)

	requestsTotal = prometheus.NewCounterVec(
		prometheus.CounterOpts{
			Name: "inferedge_requests_total",
			Help: "Embedding requests by lane, outcome and status class",
		},
		[]string{"lane", "outcome", "code_class"},
	)
)

// observedWriter remembers the status and error code a handler answered with.
type observedWriter struct {
	http.ResponseWriter
	status int
	code   string
}

func (o *observedWriter) WriteHeader(status int) {
	o.status = status
	o.ResponseWriter.WriteHeader(status)
}

// observation records one request's SLI metrics when done is called.
type observation struct {
	writer *observedWriter
	lane   string
	start  time.Time
}

func observe(w http.ResponseWriter, lane string) (*observation, http.ResponseWriter) {
	ow := &observedWriter{ResponseWriter: w, status: http.StatusOK}
	return &observation{writer: ow, lane: lane, start: time.Now()}, ow
}

func (o *observation) done() {
	outcome := outcomeOf(o.writer.status, o.writer.code)
	requestDuration.WithLabelValues(o.lane, outcome).Observe(time.Since(o.start).Seconds())
	requestsTotal.WithLabelValues(o.lane, outcome, strconv.Itoa(o.writer.status/100)+"xx").Inc()
}

func outcomeOf(status int, code string) string {
	switch {
	case status == http.StatusOK:
		return "ok"
	case code == "overloaded":
		return "rejected"
	case code == "deadline_exceeded":
		return "deadline"
	case status < 500:
		return "invalid"
	default:
		return "error"
	}
}

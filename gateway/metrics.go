package main

import (
	"net/http"
	"strconv"
	"time"

	"github.com/prometheus/client_golang/prometheus"
	"github.com/prometheus/client_golang/prometheus/promhttp"
)

var (
	httpRequestsTotal = prometheus.NewCounterVec(
		prometheus.CounterOpts{
			Name: "http_requests_total",
			Help: "Total number of HTTP requests handled by the gateway",
		},
		[]string{"route", "status"},
	)

	httpRequestDuration = prometheus.NewHistogramVec(
		prometheus.HistogramOpts{
			Name:    "http_request_duration_seconds",
			Help:    "Gateway HTTP request latency",
			Buckets: prometheus.DefBuckets,
		},
		[]string{"route"},
	)

	cacheHitsTotal = prometheus.NewCounter(
		prometheus.CounterOpts{
			Name: "cache_hits_total",
			Help: "Total number of Redis cache hits",
		},
	)

	cacheMissesTotal = prometheus.NewCounter(
		prometheus.CounterOpts{
			Name: "cache_misses_total",
			Help: "Total number of Redis cache misses",
		},
	)

	admissionRejectedTotal = prometheus.NewCounter(
		prometheus.CounterOpts{
			Name: "admission_rejected_total",
			Help: "Total requests rejected by bounded admission control",
		},
	)

	// New in M1 step 3; new metrics get the inferedge_ prefix.
	cacheSkippedTotal = prometheus.NewCounterVec(
		prometheus.CounterOpts{
			Name: "inferedge_cache_skipped_total",
			Help: "Cache lookups or writes skipped because the model info was unknown or invalid",
		},
		[]string{"reason"},
	)

	cacheErrorsTotal = prometheus.NewCounterVec(
		prometheus.CounterOpts{
			Name: "inferedge_cache_errors_total",
			Help: "Redis errors or bad cached values, by operation (get, set)",
		},
		[]string{"op"},
	)

	// New in M1 step 5. stage: before_send, waiting_for_worker, worker.
	deadlineDroppedTotal = prometheus.NewCounterVec(
		prometheus.CounterOpts{
			Name: "inferedge_deadline_dropped_total",
			Help: "Requests answered 503 deadline_exceeded, by lane and where the deadline ran out",
		},
		[]string{"lane", "stage"},
	)

	// New in M1 step 6.
	admissionRejectedByReason = prometheus.NewCounterVec(
		prometheus.CounterOpts{
			Name: "inferedge_admission_rejected_total",
			Help: "Requests rejected by admission, by lane and reason (capacity, rate_limit)",
		},
		[]string{"lane", "reason"},
	)

	inFlightTexts = prometheus.NewGaugeVec(
		prometheus.GaugeOpts{
			Name: "inferedge_inflight_texts",
			Help: "Texts admitted and not yet answered by the worker, by lane",
		},
		[]string{"lane"},
	)

	offeredTexts = prometheus.NewCounterVec(
		prometheus.CounterOpts{
			Name: "inferedge_offered_texts_total",
			Help: "Texts that asked for admission (admitted or rejected; cache hits excluded), by lane. KEDA scales workers on its rate (M2 step 9)",
		},
		[]string{"lane"},
	)

	workersReady = prometheus.NewGauge(
		prometheus.GaugeOpts{
			Name: "inferedge_workers_ready",
			Help: "Ready worker pods the gateway sees (headless service DNS; 1 without WORKER_REPLICAS_DNS)",
		},
	)

	admissionLimit = prometheus.NewGaugeVec(
		prometheus.GaugeOpts{
			Name: "inferedge_admission_limit",
			Help: "Admission limit in texts in flight, from Little's law (capacity x latency target)",
		},
		[]string{"lane"},
	)

	// New in M3 step 2 (API keys and rate limits).
	authRejected = prometheus.NewCounterVec(
		prometheus.CounterOpts{
			Name: "inferedge_auth_rejected_total",
			Help: "Requests answered 401, by reason (missing or invalid API key)",
		},
		[]string{"reason"},
	)

	rateLimitErrors = prometheus.NewCounter(
		prometheus.CounterOpts{
			Name: "inferedge_ratelimit_errors_total",
			Help: "Rate-limit checks that failed (Redis error or timeout); the request was let through",
		},
	)

	asyncJobsQueuedTotal = prometheus.NewCounter(
		prometheus.CounterOpts{
			Name: "async_jobs_queued_total",
			Help: "Total number of async jobs queued",
		},
	)
)

func initMetrics() {
	prometheus.MustRegister(
		httpRequestsTotal,
		httpRequestDuration,
		cacheHitsTotal,
		cacheMissesTotal,
		admissionRejectedTotal,
		asyncJobsQueuedTotal,
		cacheSkippedTotal,
		cacheErrorsTotal,
		deadlineDroppedTotal,
		admissionRejectedByReason,
		inFlightTexts,
		admissionLimit,
		workersReady,
		offeredTexts,
		authRejected,
		rateLimitErrors,
		requestDuration,
		requestsTotal,
		generateFirstToken,
		generateTokensTotal,
	)
	initMetricSeries()
}

// initMetricSeries creates every known label combination of the counters
// that incidents show up in, at 0. Without this a series is born at its
// first value (say 16 deadline drops in one scrape), and rate() and
// increase() ignore that first burst, because they need an earlier sample
// (M3 Problem 6).
func initMetricSeries() {
	for _, lane := range []string{laneInteractive, laneBulk, laneGenerate} {
		offeredTexts.WithLabelValues(lane)
		for _, reason := range []string{"capacity", "rate_limit"} {
			admissionRejectedByReason.WithLabelValues(lane, reason)
		}
		for _, oc := range [][2]string{{"ok", "2xx"}, {"invalid", "4xx"}, {"rejected", "5xx"}, {"deadline", "5xx"}, {"error", "5xx"}} {
			requestsTotal.WithLabelValues(lane, oc[0], oc[1])
		}
	}
	for _, lane := range []string{laneInteractive, laneBulk} {
		for _, stage := range []string{"before_send", "waiting_for_worker", "worker"} {
			deadlineDroppedTotal.WithLabelValues(lane, stage)
		}
	}
	for _, reason := range []string{"missing", "invalid"} {
		authRejected.WithLabelValues(reason)
	}
}

type statusRecorder struct {
	http.ResponseWriter
	status int
}

func (r *statusRecorder) WriteHeader(status int) {
	r.status = status
	r.ResponseWriter.WriteHeader(status)
}

func metricsMiddleware(
	route string,
	handler http.HandlerFunc,
) http.HandlerFunc {
	return func(w http.ResponseWriter, r *http.Request) {
		start := time.Now()

		recorder := &statusRecorder{
			ResponseWriter: w,
			status:         http.StatusOK,
		}

		handler(recorder, r)

		duration := time.Since(start).Seconds()

		httpRequestsTotal.WithLabelValues(
			route,
			strconv.Itoa(recorder.status),
		).Inc()

		httpRequestDuration.WithLabelValues(
			route,
		).Observe(duration)
	}
}

func metricsHandler(
	w http.ResponseWriter,
	r *http.Request,
) {
	promhttp.Handler().ServeHTTP(w, r)
}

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
	)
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

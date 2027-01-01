package main

import (
	"context"
	"fmt"
	"net/http"
)

func healthHandler(w http.ResponseWriter, r *http.Request) {
	writeJSON(
		w,
		http.StatusOK,
		map[string]string{
			"status":  "ok",
			"service": "gateway",
		},
	)
}

func main() {
	shutdownTracing := initTracing(context.Background())
	defer func() { _ = shutdownTracing(context.Background()) }()

	initRedis()
	initAdmission()
	initHTTP()
	initAuth() // after initRedis and initHTTP
	initMetrics()
	startWorkerWatcher(context.Background())

	// Traced routes get a server span each and need an API key; /healthz and
	// /metrics get neither.
	routes := []struct {
		pattern, name string
		handler       http.HandlerFunc
	}{
		{"/v1/embed", "/v1/embed", embedHandler},
		{"/v1/rerank", "/v1/rerank", rerankHandler},
		{"/v1/generate", "/v1/generate", generateHandler},
		{"/v1/inference", "/v1/inference", inferenceHandler}, // v1 alias until M2 (design.md 7.1)
		{"/v1/jobs", "/v1/jobs", createJobHandler},
		{"/v1/jobs/", "/v1/jobs/{id}", getJobHandler},
	}
	for _, route := range routes {
		http.Handle(route.pattern, traced(route.name, metricsMiddleware(route.name, requireAPIKey(route.handler))))
	}

	http.HandleFunc("/healthz", metricsMiddleware("/healthz", healthHandler))
	http.HandleFunc("/metrics", metricsHandler)

	fmt.Println("InferEdge gateway running on :8080")

	if err := http.ListenAndServe(":8080", nil); err != nil {
		panic(err)
	}
}

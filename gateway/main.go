package main

import (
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
	initRedis()
	initAdmission()
	initHTTP()
	initMetrics()

	http.HandleFunc(
		"/v1/embed",
		metricsMiddleware(
			"/v1/embed",
			embedHandler,
		),
	)

	// v1 alias, kept until M2 is finished (design.md section 7.1).
	http.HandleFunc(
		"/v1/inference",
		metricsMiddleware(
			"/v1/inference",
			inferenceHandler,
		),
	)

	http.HandleFunc(
		"/v1/jobs",
		metricsMiddleware(
			"/v1/jobs",
			createJobHandler,
		),
	)

	http.HandleFunc(
		"/v1/jobs/",
		metricsMiddleware(
			"/v1/jobs/{id}",
			getJobHandler,
		),
	)

	http.HandleFunc(
		"/healthz",
		metricsMiddleware(
			"/healthz",
			healthHandler,
		),
	)

	http.HandleFunc(
		"/metrics",
		metricsHandler,
	)

	fmt.Println("InferEdge gateway running on :8080")

	if err := http.ListenAndServe(":8080", nil); err != nil {
		panic(err)
	}
}

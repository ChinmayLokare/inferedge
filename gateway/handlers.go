package main

import (
	"bytes"
	"encoding/json"
	"fmt"
	"net/http"
	"os"
	"strings"
	"time"
)

type InferenceRequest struct {
	Text string `json:"text"`
}

type WorkerRequest struct {
	Texts []string `json:"texts"`
}

type WorkerResult struct {
	Embedding   []float64 `json:"embedding"`
	BatchSize   int       `json:"batch_size"`
	InferenceMS float64   `json:"inference_ms"`
	QueueWaitMS float64   `json:"queue_wait_ms"`
}

type WorkerResponse struct {
	Results []WorkerResult `json:"results"`
}

type InferenceResponse struct {
	RequestID   string    `json:"request_id"`
	Embedding   []float64 `json:"embedding"`
	InferenceMS float64   `json:"inference_ms"`
	CacheHit    bool      `json:"cache_hit"`
}

func inferenceHandler(
	w http.ResponseWriter,
	r *http.Request,
) {
	if r.Method != http.MethodPost {
		writeJSONError(
			w,
			http.StatusMethodNotAllowed,
			"method not allowed",
		)
		return
	}

	var request InferenceRequest

	if err := json.NewDecoder(r.Body).Decode(&request); err != nil {
		writeJSONError(
			w,
			http.StatusBadRequest,
			"invalid JSON body",
		)
		return
	}

	request.Text = strings.TrimSpace(request.Text)

	if request.Text == "" {
		writeJSONError(
			w,
			http.StatusBadRequest,
			"text is required",
		)
		return
	}

	if !tryAcquireAdmission() {
		admissionRejectedTotal.Inc()

		writeJSONError(
			w,
			http.StatusServiceUnavailable,
			"server is busy",
		)

		return
	}

	defer releaseAdmission()

	ctx := r.Context()

	cacheEnabled := os.Getenv(
		"CACHE_ENABLED",
	) != "false"

	if cacheEnabled {
		cached, hit, err := getCachedInference(
			ctx,
			request.Text,
		)

		if err == nil && hit {
			cacheHitsTotal.Inc()

			response := InferenceResponse{
				RequestID:   newRequestID(),
				Embedding:   cached.Embedding,
				InferenceMS: cached.InferenceMS,
				CacheHit:    true,
			}

			writeJSON(
				w,
				http.StatusOK,
				response,
			)

			return
		}

		cacheMissesTotal.Inc()
	}

	workerRequest := WorkerRequest{
		Texts: []string{
			request.Text,
		},
	}

	payload, err := json.Marshal(workerRequest)

	if err != nil {
		writeJSONError(
			w,
			http.StatusInternalServerError,
			"failed to encode worker request",
		)
		return
	}

	workerURL := os.Getenv(
		"WORKER_URL",
	)

	if workerURL == "" {
		workerURL = "http://localhost:8000"
	}

	client := &http.Client{
		Timeout: 10 * time.Second,
	}

	req, err := http.NewRequestWithContext(
		ctx,
		http.MethodPost,
		workerURL+"/infer",
		bytes.NewBuffer(payload),
	)

	if err != nil {
		writeJSONError(
			w,
			http.StatusInternalServerError,
			"failed to create worker request",
		)
		return
	}

	req.Header.Set(
		"Content-Type",
		"application/json",
	)

	resp, err := client.Do(req)

	if err != nil {
		writeJSONError(
			w,
			http.StatusBadGateway,
			fmt.Sprintf(
				"worker unavailable: %v",
				err,
			),
		)
		return
	}

	defer func() { _ = resp.Body.Close() }()

	if resp.StatusCode != http.StatusOK {
		writeJSONError(
			w,
			http.StatusBadGateway,
			fmt.Sprintf(
				"worker returned status %d",
				resp.StatusCode,
			),
		)
		return
	}

	var workerResponse WorkerResponse

	if err := json.NewDecoder(
		resp.Body,
	).Decode(&workerResponse); err != nil {
		writeJSONError(
			w,
			http.StatusBadGateway,
			"invalid response from worker",
		)
		return
	}

	if len(workerResponse.Results) != 1 {
		writeJSONError(
			w,
			http.StatusBadGateway,
			"unexpected embedding count from worker",
		)
		return
	}

	result := workerResponse.Results[0]

	if cacheEnabled {
		_ = setCachedInference(
			ctx,
			request.Text,
			CachedInference{
				Embedding:   result.Embedding,
				InferenceMS: result.InferenceMS,
			},
		)
	}

	response := InferenceResponse{
		RequestID:   newRequestID(),
		Embedding:   result.Embedding,
		InferenceMS: result.InferenceMS,
		CacheHit:    false,
	}

	writeJSON(
		w,
		http.StatusOK,
		response,
	)
}

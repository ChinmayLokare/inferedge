package main

import (
	"bytes"
	"encoding/json"
	"fmt"
	"net/http"
	"os"
	"strings"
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

	// The model that served the request, from the worker's registry entry.
	Model         string `json:"model"`
	ModelVersion  string `json:"model_version"`
	Normalization string `json:"normalization"`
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

	if err := decodeJSONBody(w, r, &request); err != nil {
		writeDecodeError(w, err)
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
		embedding, hit := lookupCache(ctx, request.Text)

		if hit {
			cacheHitsTotal.Inc()

			// No inference ran for a hit, so inference_ms is 0.
			response := InferenceResponse{
				RequestID:   newRequestID(),
				Embedding:   embedding,
				InferenceMS: 0,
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

	resp, err := workerClient.Do(req)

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

	served := modelInfo{
		Name:          workerResponse.Model,
		Version:       workerResponse.ModelVersion,
		Normalization: workerResponse.Normalization,
	}
	currentModel.Store(&served)

	if cacheEnabled {
		storeCache(ctx, served, request.Text, result.Embedding)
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

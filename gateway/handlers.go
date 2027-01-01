package main

// POST /v1/embed (design.md section 7.1) and its v1 alias POST /v1/inference.
// Both run embedTexts: validate, look each text up in the cache, send only
// the misses to the worker in one call, cache what comes back.

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"os"
	"strconv"
	"strings"
	"time"

	"go.opentelemetry.io/otel/attribute"
)

// cacheWriteTimeout bounds a cache write that runs after the request's
// deadline may have passed: the embedding is already paid for.
const cacheWriteTimeout = 100 * time.Millisecond

// Limits and the default model; set from the ConfigMap in initHTTP.
const (
	defaultMaxTexts     = 64
	defaultMaxTextBytes = 8 << 10 // 8 KiB per text
	defaultModelName    = "minilm-l6-v2"
)

var (
	maxTexts     = defaultMaxTexts
	maxTextBytes = defaultMaxTextBytes
	defaultModel = defaultModelName
)

// v1 shapes, kept for /v1/inference.
type InferenceRequest struct {
	Text string `json:"text"`
}

type InferenceResponse struct {
	RequestID   string    `json:"request_id"`
	Embedding   []float64 `json:"embedding"`
	InferenceMS float64   `json:"inference_ms"`
	CacheHit    bool      `json:"cache_hit"`
}

// /v1/embed shapes.
type EmbedRequest struct {
	Texts      []string `json:"texts"`
	Model      string   `json:"model"`
	Lane       string   `json:"lane"`
	DeadlineMS *int     `json:"deadline_ms"`
}

type ModelRef struct {
	Name    string `json:"name"`
	Version string `json:"version"`
}

type Timing struct {
	QueueMS     float64 `json:"queue_ms"`
	InferenceMS float64 `json:"inference_ms"`
}

type EmbedResponse struct {
	RequestID  string      `json:"request_id"`
	Model      ModelRef    `json:"model"`
	Embeddings [][]float64 `json:"embeddings"`
	CacheHits  []bool      `json:"cache_hits"`
	Timing     Timing      `json:"timing"`
}

// Worker /infer shapes.
type WorkerRequest struct {
	Texts []string `json:"texts"`
	Lane  string   `json:"lane"`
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

// embedResult is what embedTexts returns to either handler.
type embedResult struct {
	Embeddings [][]float64
	CacheHits  []bool
	Model      modelInfo
	Timing     Timing
}

// validateTexts trims each text in place and checks the limits.
func validateTexts(texts []string) *apiError {
	if len(texts) == 0 || len(texts) > maxTexts {
		return &apiError{http.StatusBadRequest, "invalid_input",
			fmt.Sprintf("texts must have 1 to %d items, got %d", maxTexts, len(texts))}
	}
	for i := range texts {
		texts[i] = strings.TrimSpace(texts[i])
		if texts[i] == "" {
			return &apiError{http.StatusBadRequest, "invalid_input", fmt.Sprintf("texts[%d] is blank", i)}
		}
		if len(texts[i]) > maxTextBytes {
			return &apiError{http.StatusBadRequest, "text_too_large",
				fmt.Sprintf("texts[%d] is %d bytes; the limit is %d", i, len(texts[i]), maxTextBytes)}
		}
	}
	return nil
}

// resolveModel returns the model to use, or an error for one not served.
func resolveModel(requested string) (string, *apiError) {
	if requested == "" || requested == defaultModel {
		return defaultModel, nil
	}
	return "", &apiError{http.StatusBadRequest, "unknown_model",
		fmt.Sprintf("model %q is not served; available: %s", requested, defaultModel)}
}

func cacheEnabled() bool {
	return os.Getenv("CACHE_ENABLED") != "false"
}

// embedTexts embeds already-validated texts with the named model.
func embedTexts(ctx context.Context, model, lane string, texts []string) (*embedResult, *apiError) {
	result := &embedResult{
		Embeddings: make([][]float64, len(texts)),
		CacheHits:  make([]bool, len(texts)),
	}

	var missIdx []int
	useCache := cacheEnabled()
	// One snapshot for the whole request, so a rollout mid-request can't
	// mix embeddings from two versions.
	known := currentModel.Load()

	for i, text := range texts {
		if useCache {
			if known == nil || known.Name == model {
				if embedding, hit := lookupCache(ctx, known, text); hit {
					cacheHitsTotal.Inc()
					result.Embeddings[i] = embedding
					result.CacheHits[i] = true
					continue
				}
			}
			cacheMissesTotal.Inc()
		}
		missIdx = append(missIdx, i)
	}

	if len(missIdx) == 0 {
		result.Model = *known // every text hit, so known is set
		return result, nil
	}

	// Never forward a request that can't finish in time.
	if deadline, ok := ctx.Deadline(); ok && time.Until(deadline) < minForward {
		return nil, deadlineError(lane, "before_send")
	}

	annotate(ctx, attribute.String("inferedge.lane", lane), attribute.Int("inferedge.texts", len(texts)),
		attribute.Int("inferedge.cache_misses", len(missIdx)))

	// Admission counts only the texts the worker will compute.
	if !tryAcquireAdmission(lane, len(missIdx)) {
		return nil, rejectCapacity(lane)
	}
	defer releaseAdmission(lane, len(missIdx))

	misses := make([]string, len(missIdx))
	for j, i := range missIdx {
		misses[j] = texts[i]
	}

	worker, apiErr := callWorker(ctx, lane, misses)
	if apiErr != nil {
		return nil, apiErr
	}

	served := modelInfo{
		Name:          worker.Model,
		Version:       worker.ModelVersion,
		Normalization: worker.Normalization,
	}
	currentModel.Store(&served)

	if served.Name != model {
		return nil, &apiError{http.StatusBadGateway, "model_mismatch",
			fmt.Sprintf("asked for model %q, worker served %q", model, served.Name)}
	}
	result.Model = served

	for j, i := range missIdx {
		r := worker.Results[j]
		result.Embeddings[i] = r.Embedding
		result.Timing.QueueMS = max(result.Timing.QueueMS, r.QueueWaitMS)
		result.Timing.InferenceMS = max(result.Timing.InferenceMS, r.InferenceMS)
		if useCache {
			writeCtx, cancel := context.WithTimeout(context.WithoutCancel(ctx), cacheWriteTimeout)
			storeCache(writeCtx, served, texts[i], r.Embedding)
			cancel()
		}
	}

	return result, nil
}

func workerURL() string {
	if url := os.Getenv("WORKER_URL"); url != "" {
		return url
	}
	return "http://localhost:8000"
}

// callWorker sends texts to the worker and checks it answered one result each.
func callWorker(ctx context.Context, lane string, texts []string) (*WorkerResponse, *apiError) {
	if workerTransportMode == "grpc" {
		return callWorkerGRPC(ctx, lane, texts)
	}
	var worker WorkerResponse
	if apiErr := postToWorker(ctx, lane, "/infer", WorkerRequest{Texts: texts, Lane: lane}, &worker); apiErr != nil {
		return nil, apiErr
	}
	if len(worker.Results) != len(texts) {
		return nil, &apiError{http.StatusBadGateway, "worker_error",
			fmt.Sprintf("worker returned %d embeddings for %d texts", len(worker.Results), len(texts))}
	}
	return &worker, nil
}

// postToWorker POSTs body as JSON to the worker's HTTP path with the
// request's deadline header and decodes the reply into out, mapping
// failures to API errors (deadline drops are counted under lane).
func postToWorker(ctx context.Context, lane, path string, body, out any) *apiError {
	payload, err := json.Marshal(body)
	if err != nil {
		return &apiError{http.StatusInternalServerError, "internal", "failed to encode worker request"}
	}

	req, err := http.NewRequestWithContext(ctx, http.MethodPost, workerURL()+path, bytes.NewReader(payload))
	if err != nil {
		return &apiError{http.StatusInternalServerError, "internal", "failed to create worker request"}
	}
	req.Header.Set("Content-Type", "application/json")
	if deadline, ok := ctx.Deadline(); ok {
		req.Header.Set(deadlineHeader, strconv.FormatInt(deadline.UnixMilli(), 10))
	}

	resp, err := workerClient.Do(req)
	if err != nil {
		if errors.Is(err, context.DeadlineExceeded) {
			return deadlineError(lane, "waiting_for_worker")
		}
		return &apiError{http.StatusBadGateway, "worker_unavailable", fmt.Sprintf("worker unavailable: %v", err)}
	}
	defer func() { _ = resp.Body.Close() }()

	if resp.StatusCode != http.StatusOK {
		var detail struct {
			Detail string `json:"detail"`
		}
		_ = json.NewDecoder(resp.Body).Decode(&detail)
		if resp.StatusCode == http.StatusServiceUnavailable && detail.Detail == "deadline_exceeded" {
			return deadlineError(lane, "worker")
		}
		return &apiError{http.StatusBadGateway, "worker_error",
			fmt.Sprintf("worker returned status %d", resp.StatusCode)}
	}

	if err := json.NewDecoder(resp.Body).Decode(out); err != nil {
		if errors.Is(err, context.DeadlineExceeded) {
			return deadlineError(lane, "waiting_for_worker")
		}
		return &apiError{http.StatusBadGateway, "worker_error", "invalid response from worker"}
	}
	return nil
}

func embedHandler(w http.ResponseWriter, r *http.Request) {
	obs, w := observe(w, laneInteractive)
	defer obs.done()

	if r.Method != http.MethodPost {
		writeJSONError(w, http.StatusMethodNotAllowed, "method not allowed")
		return
	}

	var request EmbedRequest
	if err := decodeJSONBody(w, r, &request); err != nil {
		writeDecodeError(w, err)
		return
	}

	model, apiErr := resolveModel(request.Model)
	if apiErr == nil {
		apiErr = validateTexts(request.Texts)
	}
	lane, laneErr := resolveLane(request.Lane)
	if apiErr == nil {
		apiErr = laneErr
	}
	if laneErr == nil {
		obs.lane = lane
	}
	budget, deadlineErr := resolveDeadline(lane, request.DeadlineMS)
	if apiErr == nil {
		apiErr = deadlineErr
	}
	if apiErr != nil {
		writeAPIError(w, *apiErr)
		return
	}

	if apiErr := chargeTenant(w, r, lane, len(request.Texts)); apiErr != nil {
		writeAPIError(w, *apiErr)
		return
	}

	ctx, cancel := context.WithTimeout(r.Context(), budget)
	defer cancel()

	result, apiErr := embedTexts(ctx, model, lane, request.Texts)
	if apiErr != nil {
		writeAPIError(w, *apiErr)
		return
	}

	writeJSON(w, http.StatusOK, EmbedResponse{
		RequestID:  requestIDFrom(r.Context()),
		Model:      ModelRef{Name: result.Model.Name, Version: result.Model.Version},
		Embeddings: result.Embeddings,
		CacheHits:  result.CacheHits,
		Timing:     result.Timing,
	})
}

// inferenceHandler is the v1 endpoint: one text, v1 response shape.
func inferenceHandler(w http.ResponseWriter, r *http.Request) {
	obs, w := observe(w, laneInteractive)
	defer obs.done()

	if r.Method != http.MethodPost {
		writeJSONError(w, http.StatusMethodNotAllowed, "method not allowed")
		return
	}

	var request InferenceRequest
	if err := decodeJSONBody(w, r, &request); err != nil {
		writeDecodeError(w, err)
		return
	}

	texts := []string{request.Text}
	if apiErr := validateTexts(texts); apiErr != nil {
		writeAPIError(w, *apiErr)
		return
	}

	if apiErr := chargeTenant(w, r, laneInteractive, 1); apiErr != nil {
		writeAPIError(w, *apiErr)
		return
	}

	// v1 requests carry no deadline_ms, so they get the default.
	ctx, cancel := context.WithTimeout(r.Context(), defaultDeadline)
	defer cancel()

	result, apiErr := embedTexts(ctx, defaultModel, laneInteractive, texts)
	if apiErr != nil {
		writeAPIError(w, *apiErr)
		return
	}

	// A hit ran no inference, so inference_ms is 0.
	writeJSON(w, http.StatusOK, InferenceResponse{
		RequestID:   requestIDFrom(r.Context()),
		Embedding:   result.Embeddings[0],
		InferenceMS: result.Timing.InferenceMS,
		CacheHit:    result.CacheHits[0],
	})
}

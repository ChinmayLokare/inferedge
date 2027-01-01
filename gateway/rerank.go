package main

// POST /v1/rerank (design.md section 7.1, M2 step 6): score passages against
// a query with the worker's cross-encoder. Same limits, deadline, admission
// and error format as /v1/embed; results are not cached.

import (
	"context"
	"fmt"
	"net/http"
	"os"
	"strings"
	"time"

	inferedgev1 "github.com/ChinmayLokare/inferedge/gateway/gen/inferedgev1"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/status"
)

const defaultRerankModelName = "ms-marco-minilm-l6"

var defaultRerankModel = defaultRerankModelName

type RerankRequest struct {
	Query      string   `json:"query"`
	Passages   []string `json:"passages"`
	Model      string   `json:"model"`
	DeadlineMS *int     `json:"deadline_ms"`
}

type RerankResponse struct {
	RequestID string    `json:"request_id"`
	Model     ModelRef  `json:"model"`
	Scores    []float64 `json:"scores"`
	Timing    Timing    `json:"timing"`
}

// workerRerank is the worker's reply on either transport.
type workerRerank struct {
	Scores       []float64 `json:"scores"`
	InferenceMS  float64   `json:"inference_ms"`
	QueueWaitMS  float64   `json:"queue_wait_ms"`
	Model        string    `json:"model"`
	ModelVersion string    `json:"model_version"`
}

func initRerank() {
	if name := os.Getenv("DEFAULT_RERANK_MODEL"); name != "" {
		defaultRerankModel = name
	}
}

func rerankHandler(w http.ResponseWriter, r *http.Request) {
	obs, w := observe(w, laneInteractive)
	defer obs.done()

	if r.Method != http.MethodPost {
		writeJSONError(w, http.StatusMethodNotAllowed, "method not allowed")
		return
	}

	var request RerankRequest
	if err := decodeJSONBody(w, r, &request); err != nil {
		writeDecodeError(w, err)
		return
	}

	query := strings.TrimSpace(request.Query)
	var apiErr *apiError
	switch {
	case query == "":
		apiErr = &apiError{http.StatusBadRequest, "invalid_input", "query is required"}
	case len(query) > maxTextBytes:
		apiErr = &apiError{http.StatusBadRequest, "text_too_large",
			fmt.Sprintf("query is %d bytes; the limit is %d", len(query), maxTextBytes)}
	case request.Model != "" && request.Model != defaultRerankModel:
		apiErr = &apiError{http.StatusBadRequest, "unknown_model",
			fmt.Sprintf("model %q is not served; available: %s", request.Model, defaultRerankModel)}
	}
	if apiErr == nil {
		apiErr = validateTexts(request.Passages)
	}
	budget, deadlineErr := resolveDeadline(laneInteractive, request.DeadlineMS)
	if apiErr == nil {
		apiErr = deadlineErr
	}
	if apiErr != nil {
		writeAPIError(w, *apiErr)
		return
	}

	if apiErr := chargeTenant(w, r, laneInteractive, len(request.Passages)); apiErr != nil {
		writeAPIError(w, *apiErr)
		return
	}

	ctx, cancel := context.WithTimeout(r.Context(), budget)
	defer cancel()

	result, apiErr := rerankPassages(ctx, query, request.Passages)
	if apiErr != nil {
		writeAPIError(w, *apiErr)
		return
	}

	writeJSON(w, http.StatusOK, RerankResponse{
		RequestID: requestIDFrom(r.Context()),
		Model:     ModelRef{Name: result.Model, Version: result.ModelVersion},
		Scores:    result.Scores,
		Timing:    Timing{QueueMS: result.QueueWaitMS, InferenceMS: result.InferenceMS},
	})
}

// rerankPassages checks the deadline and admission (each passage is one
// unit of work), then calls the worker.
func rerankPassages(ctx context.Context, query string, passages []string) (*workerRerank, *apiError) {
	if deadline, ok := ctx.Deadline(); ok && time.Until(deadline) < minForward {
		return nil, deadlineError(laneInteractive, "before_send")
	}
	if !tryAcquireAdmission(laneInteractive, len(passages)) {
		return nil, rejectCapacity(laneInteractive)
	}
	defer releaseAdmission(laneInteractive, len(passages))

	var result *workerRerank
	var apiErr *apiError
	if workerTransportMode == "grpc" {
		result, apiErr = rerankGRPC(ctx, query, passages)
	} else {
		result = &workerRerank{}
		apiErr = postToWorker(ctx, laneInteractive, "/rerank",
			map[string]any{"query": query, "passages": passages}, result)
	}
	if apiErr != nil {
		return nil, apiErr
	}
	if len(result.Scores) != len(passages) {
		return nil, &apiError{http.StatusBadGateway, "worker_error",
			fmt.Sprintf("worker returned %d scores for %d passages", len(result.Scores), len(passages))}
	}
	if result.Model != defaultRerankModel {
		return nil, &apiError{http.StatusBadGateway, "model_mismatch",
			fmt.Sprintf("asked for model %q, worker served %q", defaultRerankModel, result.Model)}
	}
	return result, nil
}

func rerankGRPC(ctx context.Context, query string, passages []string) (*workerRerank, *apiError) {
	reply, err := grpcWorker.Rerank(ctx, &inferedgev1.RerankRequest{Query: query, Passages: passages})
	if err != nil {
		switch status.Code(err) {
		case codes.DeadlineExceeded:
			if ctx.Err() != nil {
				return nil, deadlineError(laneInteractive, "waiting_for_worker")
			}
			return nil, deadlineError(laneInteractive, "worker")
		case codes.Unavailable, codes.Canceled:
			return nil, &apiError{http.StatusBadGateway, "worker_unavailable", fmt.Sprintf("worker unavailable: %v", err)}
		default:
			return nil, &apiError{http.StatusBadGateway, "worker_error", fmt.Sprintf("worker error: %v", err)}
		}
	}
	scores := make([]float64, len(reply.GetScores()))
	for i, v := range reply.GetScores() {
		scores[i] = float64(v)
	}
	return &workerRerank{
		Scores: scores, InferenceMS: reply.GetInferenceMs(), QueueWaitMS: reply.GetQueueWaitMs(),
		Model: reply.GetModel(), ModelVersion: reply.GetModelVersion(),
	}, nil
}

package main

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	inferedgev1 "github.com/ChinmayLokare/inferedge/gateway/gen/inferedgev1"
)

// rerankWorker answers /rerank with score = index of the passage.
func rerankWorker(t *testing.T, model string) (*httptest.Server, *[]map[string]any) {
	t.Helper()
	var seen []map[string]any
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/rerank" {
			t.Errorf("path %s, want /rerank", r.URL.Path)
		}
		var body map[string]any
		_ = json.NewDecoder(r.Body).Decode(&body)
		seen = append(seen, body)
		passages, _ := body["passages"].([]any)
		scores := make([]float64, len(passages))
		for i := range scores {
			scores[i] = float64(i)
		}
		writeJSON(w, http.StatusOK, workerRerank{Scores: scores, InferenceMS: 3, QueueWaitMS: 1, Model: model, ModelVersion: "r1"})
	}))
	t.Cleanup(server.Close)
	return server, &seen
}

func TestRerankHandler(t *testing.T) {
	worker, seen := rerankWorker(t, "test-reranker")
	setupGateway(t, worker.URL, false)

	rec := postJSON(rerankHandler, "/v1/rerank", `{"query":" pump pressure ","passages":["a"," b ","c"]}`)

	if rec.Code != http.StatusOK {
		t.Fatalf("status %d: %s", rec.Code, rec.Body.String())
	}
	var resp RerankResponse
	_ = json.Unmarshal(rec.Body.Bytes(), &resp)
	if len(resp.Scores) != 3 || resp.Scores[2] != 2 || resp.Model != (ModelRef{"test-reranker", "r1"}) || resp.RequestID == "" {
		t.Errorf("response %+v", resp)
	}
	if (*seen)[0]["query"] != "pump pressure" || (*seen)[0]["passages"].([]any)[1] != "b" {
		t.Errorf("worker got %+v, want trimmed query and passages", (*seen)[0])
	}
}

func TestRerankHandlerErrors(t *testing.T) {
	worker, seen := rerankWorker(t, "test-reranker")
	setupGateway(t, worker.URL, false)

	tests := []struct {
		name, body, code string
		status           int
	}{
		{"no query", `{"query":" ","passages":["a"]}`, "invalid_input", 400},
		{"no passages", `{"query":"q","passages":[]}`, "invalid_input", 400},
		{"blank passage", `{"query":"q","passages":["a",""]}`, "invalid_input", 400},
		{"query too large", `{"query":"` + strings.Repeat("q", 8193) + `","passages":["a"]}`, "text_too_large", 400},
		{"unknown model", `{"query":"q","passages":["a"],"model":"gpt"}`, "unknown_model", 400},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			rec := postJSON(rerankHandler, "/v1/rerank", tt.body)
			if rec.Code != tt.status || decodeError(t, rec).Code != tt.code {
				t.Errorf("got %d %s, want %d %s", rec.Code, rec.Body.String(), tt.status, tt.code)
			}
		})
	}
	if len(*seen) != 0 {
		t.Errorf("worker called %d times for invalid requests", len(*seen))
	}
}

func TestRerankCountsPassagesForAdmission(t *testing.T) {
	worker, seen := rerankWorker(t, "test-reranker")
	setupGateway(t, worker.URL, false)
	t.Setenv("ADMISSION_LIMIT", "3")
	initAdmission()
	if !tryAcquireAdmission(laneInteractive, 2) {
		t.Fatal("could not take 2 slots")
	}
	defer releaseAdmission(laneInteractive, 2)

	rec := postJSON(rerankHandler, "/v1/rerank", `{"query":"q","passages":["a","b"]}`) // 2 + 2 > 3
	if rec.Code != http.StatusServiceUnavailable || decodeError(t, rec).Code != "overloaded" || len(*seen) != 0 {
		t.Errorf("got %d %s with %d worker calls; want 503 overloaded and none", rec.Code, rec.Body.String(), len(*seen))
	}
}

func TestRerankModelMismatch(t *testing.T) {
	worker, _ := rerankWorker(t, "some-other-model")
	setupGateway(t, worker.URL, false)
	rec := postJSON(rerankHandler, "/v1/rerank", `{"query":"q","passages":["a"]}`)
	if rec.Code != http.StatusBadGateway || decodeError(t, rec).Code != "model_mismatch" {
		t.Errorf("got %d %s, want 502 model_mismatch", rec.Code, rec.Body.String())
	}
}

type fakeGRPCReranker struct{ fakeGRPCWorker }

func (f *fakeGRPCReranker) Rerank(_ context.Context, req *inferedgev1.RerankRequest) (*inferedgev1.RerankResponse, error) {
	scores := make([]float32, len(req.GetPassages()))
	for i := range scores {
		scores[i] = float32(i) + 0.5
	}
	return &inferedgev1.RerankResponse{Scores: scores, Model: "test-reranker", ModelVersion: "r1"}, nil
}

func TestRerankOverGRPC(t *testing.T) {
	useGRPC(t, startGRPCServer(t, &fakeGRPCReranker{}))

	rec := postJSON(rerankHandler, "/v1/rerank", `{"query":"q","passages":["a","b"]}`)

	var resp RerankResponse
	_ = json.Unmarshal(rec.Body.Bytes(), &resp)
	if rec.Code != http.StatusOK || len(resp.Scores) != 2 || resp.Scores[1] != 1.5 {
		t.Errorf("got %d %s", rec.Code, rec.Body.String())
	}
}

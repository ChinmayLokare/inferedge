package main

import (
	"encoding/json"
	"github.com/prometheus/client_golang/prometheus/testutil"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync"
	"testing"
)

// echoWorker answers /infer with one result per text; each embedding is
// [len(text), index], so tests can check order. It records every request.
type echoWorker struct {
	mu       sync.Mutex
	requests [][]string
	server   *httptest.Server
}

func newEchoWorker(t *testing.T) *echoWorker {
	t.Helper()
	ew := &echoWorker{}
	ew.server = httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		var req WorkerRequest
		if err := json.NewDecoder(r.Body).Decode(&req); err != nil {
			w.WriteHeader(http.StatusBadRequest)
			return
		}
		ew.mu.Lock()
		ew.requests = append(ew.requests, req.Texts)
		ew.mu.Unlock()

		resp := WorkerResponse{Model: "test-model", ModelVersion: "v1", Normalization: "lowercase_collapse_whitespace"}
		for i, text := range req.Texts {
			resp.Results = append(resp.Results, WorkerResult{
				Embedding: []float64{float64(len(text)), float64(i)}, BatchSize: len(req.Texts),
				InferenceMS: 5 + float64(i), QueueWaitMS: 1 + float64(i),
			})
		}
		writeJSON(w, http.StatusOK, resp)
	}))
	t.Cleanup(ew.server.Close)
	return ew
}

func setupGateway(t *testing.T, workerURL string, cache bool) {
	t.Helper()
	t.Setenv("WORKER_URL", workerURL)
	t.Setenv("CACHE_ENABLED", map[bool]string{true: "true", false: "false"}[cache])
	t.Setenv("ADMISSION_LIMIT", "10")
	initAdmission()
	initHTTP()
}

func postJSON(handler http.HandlerFunc, path, body string) *httptest.ResponseRecorder {
	req := httptest.NewRequest(http.MethodPost, path, strings.NewReader(body))
	rec := httptest.NewRecorder()
	handler(rec, req)
	return rec
}

func decodeError(t *testing.T, rec *httptest.ResponseRecorder) errorDetail {
	t.Helper()
	var body ErrorResponse
	if err := json.Unmarshal(rec.Body.Bytes(), &body); err != nil || body.Error.Code == "" {
		t.Fatalf("error body %q is not {\"error\":{\"code\",\"message\"}}: %v", rec.Body.String(), err)
	}
	return body.Error
}

func TestValidateTexts(t *testing.T) {
	oldTexts, oldBytes := maxTexts, maxTextBytes
	maxTexts, maxTextBytes = 3, 10
	t.Cleanup(func() { maxTexts, maxTextBytes = oldTexts, oldBytes })

	tests := []struct {
		name     string
		texts    []string
		wantCode string // "" means valid
	}{
		{"one text", []string{"pump"}, ""},
		{"at the item limit", []string{"a", "b", "c"}, ""},
		{"at the byte limit", []string{"0123456789"}, ""},
		{"no texts", []string{}, "invalid_input"},
		{"over the item limit", []string{"a", "b", "c", "d"}, "invalid_input"},
		{"blank text", []string{"pump", "   "}, "invalid_input"},
		{"over the byte limit", []string{"01234567890"}, "text_too_large"},
		{"limit counts bytes, not characters", []string{"ééééééé"}, "text_too_large"}, // 14 bytes
	}

	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			err := validateTexts(tt.texts)
			switch {
			case tt.wantCode == "" && err != nil:
				t.Errorf("got error %+v, want valid", *err)
			case tt.wantCode != "" && (err == nil || err.Code != tt.wantCode):
				t.Errorf("got %+v, want code %s", err, tt.wantCode)
			}
		})
	}
}

func TestValidateTextsTrims(t *testing.T) {
	texts := []string{"  pump pressure  "}
	if err := validateTexts(texts); err != nil || texts[0] != "pump pressure" {
		t.Errorf("texts = %q, err %v; want trimmed and valid", texts, err)
	}
}

func TestResolveModel(t *testing.T) {
	for _, tt := range []struct{ in, want, code string }{
		{"", "test-model", ""},
		{"test-model", "test-model", ""},
		{"other-model", "", "unknown_model"},
	} {
		got, err := resolveModel(tt.in)
		if got != tt.want || (err == nil) != (tt.code == "") || (err != nil && err.Code != tt.code) {
			t.Errorf("resolveModel(%q) = %q, %+v; want %q, code %q", tt.in, got, err, tt.want, tt.code)
		}
	}
}

func TestEmbedHandler(t *testing.T) {
	ew := newEchoWorker(t)
	setupGateway(t, ew.server.URL, false)

	rec := postJSON(embedHandler, "/v1/embed",
		`{"texts":["Pump pressure dropped below threshold","fan","  belt  "],"lane":"interactive","deadline_ms":500}`)

	if rec.Code != http.StatusOK {
		t.Fatalf("status = %d, want 200 (body %s)", rec.Code, rec.Body.String())
	}
	var resp EmbedResponse
	if err := json.Unmarshal(rec.Body.Bytes(), &resp); err != nil {
		t.Fatalf("bad response: %v", err)
	}

	if resp.Model != (ModelRef{"test-model", "v1"}) || resp.RequestID == "" {
		t.Errorf("model %+v, request_id %q", resp.Model, resp.RequestID)
	}
	// Order kept, texts trimmed before they reach the worker.
	wantLens := []float64{37, 3, 4}
	for i, want := range wantLens {
		if resp.Embeddings[i][0] != want || resp.CacheHits[i] {
			t.Errorf("text %d: embedding %v, hit %v; want len %v, miss", i, resp.Embeddings[i], resp.CacheHits[i], want)
		}
	}
	// Timing is the slowest item: echoWorker gives 5+i and 1+i.
	if resp.Timing != (Timing{QueueMS: 3, InferenceMS: 7}) {
		t.Errorf("timing = %+v, want queue 3, inference 7", resp.Timing)
	}
	if len(ew.requests) != 1 || len(ew.requests[0]) != 3 || ew.requests[0][2] != "belt" {
		t.Errorf("worker requests = %q, want one call with 3 trimmed texts", ew.requests)
	}
}

func TestEmbedHandlerErrors(t *testing.T) {
	ew := newEchoWorker(t)
	setupGateway(t, ew.server.URL, false)

	tests := []struct {
		name       string
		method     string
		body       string
		wantStatus int
		wantCode   string
	}{
		{"wrong method", http.MethodGet, "", http.StatusMethodNotAllowed, "method_not_allowed"},
		{"invalid JSON", http.MethodPost, "{", http.StatusBadRequest, "invalid_json"},
		{"texts missing", http.MethodPost, `{}`, http.StatusBadRequest, "invalid_input"},
		{"texts not a list", http.MethodPost, `{"texts":"pump"}`, http.StatusBadRequest, "invalid_json"},
		{"blank text", http.MethodPost, `{"texts":["pump",""]}`, http.StatusBadRequest, "invalid_input"},
		{"unknown model", http.MethodPost, `{"texts":["pump"],"model":"gpt"}`, http.StatusBadRequest, "unknown_model"},
		{"too many texts", http.MethodPost, `{"texts":[` + strings.Repeat(`"a",`, 64) + `"a"]}`, http.StatusBadRequest, "invalid_input"},
		{"text too large", http.MethodPost, `{"texts":["` + strings.Repeat("a", 8193) + `"]}`, http.StatusBadRequest, "text_too_large"},
	}

	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			req := httptest.NewRequest(tt.method, "/v1/embed", strings.NewReader(tt.body))
			rec := httptest.NewRecorder()
			embedHandler(rec, req)

			if rec.Code != tt.wantStatus {
				t.Fatalf("status = %d, want %d (body %s)", rec.Code, tt.wantStatus, rec.Body.String())
			}
			if got := decodeError(t, rec); got.Code != tt.wantCode || got.Message == "" {
				t.Errorf("error = %+v, want code %s with a message", got, tt.wantCode)
			}
			if tt.wantStatus == http.StatusMethodNotAllowed && rec.Header().Get("Allow") != http.MethodPost {
				t.Errorf("405 without Allow: POST")
			}
		})
	}

	if len(ew.requests) != 0 {
		t.Errorf("worker called %d times for invalid requests, want 0", len(ew.requests))
	}
}

func TestEmbedHandlerOverloadedSetsRetryAfter(t *testing.T) {
	ew := newEchoWorker(t)
	setupGateway(t, ew.server.URL, false)
	t.Setenv("ADMISSION_LIMIT", "1")
	initAdmission()
	if !tryAcquireAdmission(laneInteractive, 1) {
		t.Fatal("could not take the only slot")
	}
	defer releaseAdmission(laneInteractive, 1)

	rec := postJSON(embedHandler, "/v1/embed", `{"texts":["pump"]}`)

	if rec.Code != http.StatusServiceUnavailable || rec.Header().Get("Retry-After") == "" {
		t.Fatalf("status %d, Retry-After %q; want 503 with Retry-After", rec.Code, rec.Header().Get("Retry-After"))
	}
	if got := decodeError(t, rec); got.Code != "overloaded" {
		t.Errorf("code = %s, want overloaded", got.Code)
	}
	if got := testutil.ToFloat64(admissionRejectedByReason.WithLabelValues(laneInteractive, "capacity")); got < 1 {
		t.Errorf("inferedge_admission_rejected_total{reason=capacity} = %v, want >= 1", got)
	}
}

func TestEmbedHandlerWorkerFailures(t *testing.T) {
	tests := []struct {
		name     string
		status   int
		body     string
		wantCode string
	}{
		{"worker 500", 500, `{"detail":"boom"}`, "worker_error"},
		{"worker returns too few results", 200, oneEmbedding, "worker_error"}, // 1 result for 2 texts
		{"worker serves another model", 200,
			`{"results":[{"embedding":[1]},{"embedding":[2]}],"model":"other","model_version":"v1","normalization":"collapse_whitespace"}`,
			"model_mismatch"},
	}

	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			worker, _ := fakeWorker(t, tt.status, tt.body)
			setupGateway(t, worker.URL, false)

			rec := postJSON(embedHandler, "/v1/embed", `{"texts":["pump","fan"]}`)

			if rec.Code != http.StatusBadGateway {
				t.Fatalf("status = %d, want 502 (body %s)", rec.Code, rec.Body.String())
			}
			if got := decodeError(t, rec); got.Code != tt.wantCode {
				t.Errorf("code = %s, want %s", got.Code, tt.wantCode)
			}
		})
	}
	currentModel.Store(nil)
}

func TestInferenceAliasKeepsV1Shape(t *testing.T) {
	ew := newEchoWorker(t)
	setupGateway(t, ew.server.URL, false)

	rec := postJSON(inferenceHandler, "/v1/inference", `{"text":"pump"}`)

	if rec.Code != http.StatusOK {
		t.Fatalf("status = %d (body %s)", rec.Code, rec.Body.String())
	}
	var raw map[string]json.RawMessage
	if err := json.Unmarshal(rec.Body.Bytes(), &raw); err != nil {
		t.Fatalf("bad response: %v", err)
	}
	for _, key := range []string{"request_id", "embedding", "inference_ms", "cache_hit"} {
		if _, ok := raw[key]; !ok {
			t.Errorf("v1 response is missing %q: %s", key, rec.Body.String())
		}
	}
	if len(raw) != 4 {
		t.Errorf("v1 response has extra fields: %s", rec.Body.String())
	}
}

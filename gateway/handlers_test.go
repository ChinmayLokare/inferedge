package main

import (
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
)

// fakeWorker returns a test server that answers /infer with the given
// status and body, and counts how often it was called.
func fakeWorker(t *testing.T, status int, body string) (*httptest.Server, *int) {
	t.Helper()
	calls := 0

	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		calls++
		if r.URL.Path != "/infer" {
			t.Errorf("worker got path %q, want /infer", r.URL.Path)
		}
		w.WriteHeader(status)
		_, _ = w.Write([]byte(body))
	}))
	t.Cleanup(server.Close)

	return server, &calls
}

const oneEmbedding = `{"results":[{"embedding":[0.25,-0.5,0.125],"batch_size":1,"inference_ms":5.5,"queue_wait_ms":0.1}],` +
	`"model":"test-model","model_version":"v1","normalization":"lowercase_collapse_whitespace"}`

func TestInferenceHandler(t *testing.T) {
	tests := []struct {
		name         string
		method       string
		body         string
		workerStatus int
		workerBody   string
		wantStatus   int
		wantCalls    int
	}{
		{"wrong method", http.MethodGet, "", 200, oneEmbedding, http.StatusMethodNotAllowed, 0},
		{"invalid JSON", http.MethodPost, "{not json", 200, oneEmbedding, http.StatusBadRequest, 0},
		{"missing text", http.MethodPost, `{}`, 200, oneEmbedding, http.StatusBadRequest, 0},
		{"blank text", http.MethodPost, `{"text":"   "}`, 200, oneEmbedding, http.StatusBadRequest, 0},
		{"success", http.MethodPost, `{"text":"pump pressure dropped"}`, 200, oneEmbedding, http.StatusOK, 1},
		{"worker error status", http.MethodPost, `{"text":"pump"}`, 500, `oops`, http.StatusBadGateway, 1},
		{"worker invalid JSON", http.MethodPost, `{"text":"pump"}`, 200, `not json`, http.StatusBadGateway, 1},
		{"worker wrong count", http.MethodPost, `{"text":"pump"}`, 200, `{"results":[]}`, http.StatusBadGateway, 1},
	}

	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			worker, calls := fakeWorker(t, tt.workerStatus, tt.workerBody)
			t.Setenv("WORKER_URL", worker.URL)
			t.Setenv("CACHE_ENABLED", "false") // no Redis needed
			t.Setenv("ADMISSION_LIMIT", "10")
			initAdmission()
			initHTTP()

			req := httptest.NewRequest(tt.method, "/v1/inference", strings.NewReader(tt.body))
			rec := httptest.NewRecorder()
			inferenceHandler(rec, req)

			if rec.Code != tt.wantStatus {
				t.Fatalf("status = %d, want %d (body %s)", rec.Code, tt.wantStatus, rec.Body.String())
			}
			if *calls != tt.wantCalls {
				t.Errorf("worker calls = %d, want %d", *calls, tt.wantCalls)
			}
			if got := rec.Header().Get("Content-Type"); got != "application/json" {
				t.Errorf("Content-Type = %q, want application/json", got)
			}

			if tt.wantStatus == http.StatusOK {
				var resp InferenceResponse
				if err := json.Unmarshal(rec.Body.Bytes(), &resp); err != nil {
					t.Fatalf("response is not JSON: %v", err)
				}
				if len(resp.Embedding) != 3 || resp.CacheHit || resp.RequestID == "" {
					t.Errorf("unexpected response %+v", resp)
				}
			}
		})
	}
}

func TestInferenceHandlerRejectsWhenAdmissionFull(t *testing.T) {
	worker, calls := fakeWorker(t, 200, oneEmbedding)
	t.Setenv("WORKER_URL", worker.URL)
	t.Setenv("CACHE_ENABLED", "false")
	t.Setenv("ADMISSION_LIMIT", "1")
	initAdmission()
	initHTTP()

	if !tryAcquireAdmission(laneInteractive, 1) { // occupy the only slot
		t.Fatal("could not take the only admission slot")
	}
	defer releaseAdmission(laneInteractive, 1)

	req := httptest.NewRequest(http.MethodPost, "/v1/inference", strings.NewReader(`{"text":"pump"}`))
	rec := httptest.NewRecorder()
	inferenceHandler(rec, req)

	if rec.Code != http.StatusServiceUnavailable {
		t.Fatalf("status = %d, want 503", rec.Code)
	}
	if *calls != 0 {
		t.Errorf("worker was called %d times; a rejected request must not reach it", *calls)
	}
}

func TestCreateJobHandlerValidation(t *testing.T) {
	tests := []struct {
		name       string
		method     string
		body       string
		wantStatus int
	}{
		{"wrong method", http.MethodGet, "", http.StatusMethodNotAllowed},
		{"invalid JSON", http.MethodPost, "{", http.StatusBadRequest},
		{"blank text", http.MethodPost, `{"text":" "}`, http.StatusBadRequest},
	}

	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			req := httptest.NewRequest(tt.method, "/v1/jobs", strings.NewReader(tt.body))
			rec := httptest.NewRecorder()
			createJobHandler(rec, req)

			if rec.Code != tt.wantStatus {
				t.Errorf("status = %d, want %d", rec.Code, tt.wantStatus)
			}
		})
	}
}

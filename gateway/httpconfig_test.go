package main

import (
	"net"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync/atomic"
	"testing"
	"time"
)

func TestEnvInt(t *testing.T) {
	tests := []struct {
		name string
		env  string
		want int
	}{
		{"unset", "", 7},
		{"valid", "42", 42},
		{"zero", "0", 7},
		{"negative", "-1", 7},
		{"garbage", "1MB", 7},
	}

	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			t.Setenv("TEST_ENV_INT", tt.env)
			if got := envInt("TEST_ENV_INT", 7); got != tt.want {
				t.Errorf("envInt = %d, want %d", got, tt.want)
			}
		})
	}
}

func TestInitHTTPConfig(t *testing.T) {
	t.Setenv("MAX_BODY_BYTES", "2048")
	t.Setenv("WORKER_MAX_IDLE_CONNS", "33")
	initHTTP()

	if maxBodyBytes != 2048 {
		t.Errorf("maxBodyBytes = %d, want 2048", maxBodyBytes)
	}
	transport, ok := workerClient.Transport.(*http.Transport)
	if !ok {
		t.Fatalf("transport is %T, want *http.Transport", workerClient.Transport)
	}
	if transport.MaxIdleConnsPerHost != 33 {
		t.Errorf("MaxIdleConnsPerHost = %d, want 33", transport.MaxIdleConnsPerHost)
	}
	if workerClient.Timeout != maxDeadline+time.Second {
		t.Errorf("Timeout = %v, want max deadline + 1 s (%v)", workerClient.Timeout, maxDeadline+time.Second)
	}
}

func TestBodySizeLimit(t *testing.T) {
	tests := []struct {
		name       string
		limit      string
		body       string
		wantStatus int
		wantError  string
	}{
		{"under the limit", "64", `{"text":"pump"}`, http.StatusOK, ""},
		{"over the limit", "64", `{"text":"` + strings.Repeat("x", 100) + `"}`, http.StatusBadRequest, "request body too large"},
		{"invalid JSON under the limit", "64", `{"text":`, http.StatusBadRequest, "invalid JSON body"},
	}

	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			worker, calls := fakeWorker(t, 200, oneEmbedding)
			t.Setenv("WORKER_URL", worker.URL)
			t.Setenv("CACHE_ENABLED", "false")
			t.Setenv("MAX_BODY_BYTES", tt.limit)
			initAdmission()
			initHTTP()

			rec := httptest.NewRecorder()
			inferenceHandler(rec, httptest.NewRequest(http.MethodPost, "/v1/inference", strings.NewReader(tt.body)))

			if rec.Code != tt.wantStatus {
				t.Fatalf("status = %d, want %d (body %s)", rec.Code, tt.wantStatus, rec.Body.String())
			}
			if tt.wantError != "" && !strings.Contains(rec.Body.String(), tt.wantError) {
				t.Errorf("body = %s, want error %q", rec.Body.String(), tt.wantError)
			}
			if tt.wantStatus != http.StatusOK && *calls != 0 {
				t.Errorf("worker called %d times for a rejected body", *calls)
			}
		})
	}
}

func TestJobBodySizeLimit(t *testing.T) {
	t.Setenv("MAX_BODY_BYTES", "32")
	initHTTP()

	rec := httptest.NewRecorder()
	body := `{"text":"` + strings.Repeat("y", 64) + `"}`
	createJobHandler(rec, httptest.NewRequest(http.MethodPost, "/v1/jobs", strings.NewReader(body)))

	if rec.Code != http.StatusBadRequest || !strings.Contains(rec.Body.String(), "too large") {
		t.Errorf("got %d %s, want 400 request body too large", rec.Code, rec.Body.String())
	}
}

// The shared client must reuse one TCP connection for sequential requests;
// v1 created a new client (and connection pool) per request.
func TestWorkerConnectionsAreReused(t *testing.T) {
	var newConns atomic.Int32
	server := httptest.NewUnstartedServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		_, _ = w.Write([]byte(oneEmbedding))
	}))
	server.Config.ConnState = func(_ net.Conn, state http.ConnState) {
		if state == http.StateNew {
			newConns.Add(1)
		}
	}
	server.Start()
	t.Cleanup(server.Close)

	t.Setenv("WORKER_URL", server.URL)
	t.Setenv("CACHE_ENABLED", "false")
	initAdmission()
	initHTTP()

	for i := 0; i < 5; i++ {
		rec := httptest.NewRecorder()
		inferenceHandler(rec, httptest.NewRequest(http.MethodPost, "/v1/inference", strings.NewReader(`{"text":"pump"}`)))
		if rec.Code != http.StatusOK {
			t.Fatalf("request %d: status %d", i, rec.Code)
		}
	}

	if got := newConns.Load(); got != 1 {
		t.Errorf("worker saw %d new connections for 5 sequential requests, want 1", got)
	}
}

func TestInitHTTPReadsLimitsAndModel(t *testing.T) {
	t.Setenv("MAX_TEXTS", "8")
	t.Setenv("MAX_TEXT_BYTES", "100")
	t.Setenv("DEFAULT_MODEL", "other-model")
	initHTTP()
	t.Cleanup(func() {
		maxTexts, maxTextBytes, defaultModel = defaultMaxTexts, defaultMaxTextBytes, "test-model"
	})

	if maxTexts != 8 || maxTextBytes != 100 || defaultModel != "other-model" {
		t.Errorf("got maxTexts=%d maxTextBytes=%d defaultModel=%q", maxTexts, maxTextBytes, defaultModel)
	}
}

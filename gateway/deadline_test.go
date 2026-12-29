package main

import (
	"net/http"
	"net/http/httptest"
	"strconv"
	"sync/atomic"
	"testing"
	"time"

	"github.com/prometheus/client_golang/prometheus/testutil"
)

// slowWorker answers /infer after delay with status and body, and records the
// deadline header of the last request (0 if none) and the number of calls.
func slowWorker(t *testing.T, delay time.Duration, status int, body string) (*httptest.Server, *atomic.Int64, *atomic.Int64) {
	t.Helper()
	var header, calls atomic.Int64
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		calls.Add(1)
		v, _ := strconv.ParseInt(r.Header.Get(deadlineHeader), 10, 64)
		header.Store(v)
		select {
		case <-time.After(delay):
		case <-r.Context().Done():
			return
		}
		w.Header().Set("Content-Type", "application/json")
		w.WriteHeader(status)
		_, _ = w.Write([]byte(body))
	}))
	t.Cleanup(server.Close)
	return server, &header, &calls
}

func dropped(stage string) float64 {
	return testutil.ToFloat64(deadlineDroppedTotal.WithLabelValues(laneInteractive, stage))
}

func intPtr(v int) *int { return &v }

func TestResolveDeadline(t *testing.T) {
	tests := []struct {
		name     string
		in       *int
		want     time.Duration
		wantCode string
	}{
		{"absent uses the default", nil, defaultDeadline, ""},
		{"1 ms", intPtr(1), time.Millisecond, ""},
		{"at the maximum", intPtr(int(maxDeadline.Milliseconds())), maxDeadline, ""},
		{"zero", intPtr(0), 0, "invalid_input"},
		{"negative", intPtr(-5), 0, "invalid_input"},
		{"over the maximum", intPtr(int(maxDeadline.Milliseconds()) + 1), 0, "invalid_input"},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			got, err := resolveDeadline(laneInteractive, tt.in)
			if tt.wantCode == "" && (err != nil || got != tt.want) {
				t.Errorf("got %v, %+v; want %v", got, err, tt.want)
			}
			if tt.wantCode != "" && (err == nil || err.Code != tt.wantCode) {
				t.Errorf("got %v, %+v; want code %s", got, err, tt.wantCode)
			}
		})
	}
}

func TestDeadlineHeaderReachesWorker(t *testing.T) {
	ok := `{"results":[{"embedding":[1]}],"model":"test-model","model_version":"v1","normalization":"collapse_whitespace"}`
	worker, header, _ := slowWorker(t, 0, 200, ok)
	setupGateway(t, worker.URL, false)

	before := time.Now()
	rec := postJSON(embedHandler, "/v1/embed", `{"texts":["pump"],"deadline_ms":2000}`)
	if rec.Code != http.StatusOK {
		t.Fatalf("status %d: %s", rec.Code, rec.Body.String())
	}

	got := time.UnixMilli(header.Load())
	want := before.Add(2 * time.Second)
	if d := got.Sub(want); d < -50*time.Millisecond || d > 200*time.Millisecond {
		t.Errorf("worker got deadline %v, want about %v (off by %v)", got, want, d)
	}
	currentModel.Store(nil)
}

func TestSlowWorkerHitsDeadline(t *testing.T) {
	worker, _, calls := slowWorker(t, 2*time.Second, 200, `{}`)
	setupGateway(t, worker.URL, false)
	before := dropped("waiting_for_worker")

	start := time.Now()
	rec := postJSON(embedHandler, "/v1/embed", `{"texts":["pump"],"deadline_ms":100}`)
	elapsed := time.Since(start)

	if rec.Code != http.StatusServiceUnavailable || rec.Header().Get("Retry-After") == "" {
		t.Fatalf("status %d, Retry-After %q; want 503 with Retry-After", rec.Code, rec.Header().Get("Retry-After"))
	}
	if got := decodeError(t, rec); got.Code != "deadline_exceeded" {
		t.Errorf("code = %s, want deadline_exceeded", got.Code)
	}
	if elapsed > time.Second {
		t.Errorf("took %v; the gateway should give up at the 100 ms deadline", elapsed)
	}
	if calls.Load() != 1 || dropped("waiting_for_worker") != before+1 {
		t.Errorf("worker calls %d, waiting_for_worker drops +%v; want 1 and +1", calls.Load(), dropped("waiting_for_worker")-before)
	}
}

func TestAliasUsesDefaultDeadline(t *testing.T) {
	worker, _, _ := slowWorker(t, 2*time.Second, 200, `{}`)
	setupGateway(t, worker.URL, false)
	old := defaultDeadline
	defaultDeadline = 100 * time.Millisecond
	t.Cleanup(func() { defaultDeadline = old })

	start := time.Now()
	rec := postJSON(inferenceHandler, "/v1/inference", `{"text":"pump"}`)

	if rec.Code != http.StatusServiceUnavailable || time.Since(start) > time.Second {
		t.Errorf("status %d after %v; want 503 well before the worker's 2 s", rec.Code, time.Since(start))
	}
}

func TestTooLittleTimeLeftIsNotForwarded(t *testing.T) {
	worker, _, calls := slowWorker(t, 0, 200, `{}`)
	setupGateway(t, worker.URL, false)
	old := minForward
	minForward = 50 * time.Millisecond
	t.Cleanup(func() { minForward = old })
	before := dropped("before_send")

	rec := postJSON(embedHandler, "/v1/embed", `{"texts":["pump"],"deadline_ms":10}`)

	if rec.Code != http.StatusServiceUnavailable || decodeError(t, rec).Code != "deadline_exceeded" {
		t.Fatalf("status %d: %s; want 503 deadline_exceeded", rec.Code, rec.Body.String())
	}
	if calls.Load() != 0 || dropped("before_send") != before+1 {
		t.Errorf("worker calls %d, before_send drops +%v; want 0 and +1", calls.Load(), dropped("before_send")-before)
	}
}

func TestWorker503Mapping(t *testing.T) {
	tests := []struct {
		name       string
		body       string
		wantStatus int
		wantCode   string
	}{
		{"worker dropped it for its deadline", `{"detail":"deadline_exceeded"}`, http.StatusServiceUnavailable, "deadline_exceeded"},
		{"worker not ready is a worker error", `{"detail":"Model is not ready"}`, http.StatusBadGateway, "worker_error"},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			worker, _, _ := slowWorker(t, 0, http.StatusServiceUnavailable, tt.body)
			setupGateway(t, worker.URL, false)
			before := dropped("worker")

			rec := postJSON(embedHandler, "/v1/embed", `{"texts":["pump"]}`)

			if rec.Code != tt.wantStatus || decodeError(t, rec).Code != tt.wantCode {
				t.Errorf("got %d %s; want %d %s", rec.Code, rec.Body.String(), tt.wantStatus, tt.wantCode)
			}
			wantDrops := before
			if tt.wantCode == "deadline_exceeded" {
				wantDrops++
			}
			if dropped("worker") != wantDrops {
				t.Errorf("worker-stage drops = %v, want %v", dropped("worker"), wantDrops)
			}
		})
	}
}

func TestBadDeadlineIsRejectedBeforeAdmission(t *testing.T) {
	worker, _, calls := slowWorker(t, 0, 200, `{}`)
	setupGateway(t, worker.URL, false)

	rec := postJSON(embedHandler, "/v1/embed", `{"texts":["pump"],"deadline_ms":0}`)

	if rec.Code != http.StatusBadRequest || decodeError(t, rec).Code != "invalid_input" || calls.Load() != 0 {
		t.Errorf("got %d %s with %d worker calls; want 400 invalid_input and none", rec.Code, rec.Body.String(), calls.Load())
	}
}

package main

import (
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"sync"
	"testing"
	"time"
)

// laneWorker answers /infer and records each request's lane and deadline header.
func laneWorker(t *testing.T) (*httptest.Server, func() []WorkerRequest, func() []int64) {
	t.Helper()
	var mu sync.Mutex
	var reqs []WorkerRequest
	var deadlines []int64
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		var req WorkerRequest
		_ = json.NewDecoder(r.Body).Decode(&req)
		mu.Lock()
		reqs = append(reqs, req)
		var ms int64
		_ = json.Unmarshal([]byte(r.Header.Get(deadlineHeader)), &ms)
		deadlines = append(deadlines, ms)
		mu.Unlock()
		resp := WorkerResponse{Model: "test-model", ModelVersion: "v1", Normalization: "collapse_whitespace"}
		for range req.Texts {
			resp.Results = append(resp.Results, WorkerResult{Embedding: []float64{1}})
		}
		writeJSON(w, http.StatusOK, resp)
	}))
	t.Cleanup(server.Close)
	get := func() []WorkerRequest { mu.Lock(); defer mu.Unlock(); return append([]WorkerRequest(nil), reqs...) }
	getD := func() []int64 { mu.Lock(); defer mu.Unlock(); return append([]int64(nil), deadlines...) }
	return server, get, getD
}

func TestResolveLane(t *testing.T) {
	for _, tt := range []struct{ in, want, code string }{
		{"", laneInteractive, ""},
		{"interactive", laneInteractive, ""},
		{"bulk", laneBulk, ""},
		{"vip", "", "invalid_input"},
	} {
		got, err := resolveLane(tt.in)
		if got != tt.want || (err == nil) != (tt.code == "") || (err != nil && err.Code != tt.code) {
			t.Errorf("resolveLane(%q) = %q, %+v; want %q, code %q", tt.in, got, err, tt.want, tt.code)
		}
	}
}

func TestLaneDefaultDeadlines(t *testing.T) {
	if got, _ := resolveDeadline(laneBulk, nil); got != bulkDefaultDeadline || got != 30*time.Second {
		t.Errorf("bulk default = %v, want 30 s", got)
	}
	if got, _ := resolveDeadline(laneInteractive, nil); got != defaultDeadline {
		t.Errorf("interactive default = %v, want %v", got, defaultDeadline)
	}
	if got, _ := resolveDeadline(laneBulk, intPtr(250)); got != 250*time.Millisecond {
		t.Errorf("explicit deadline_ms on bulk = %v, want 250 ms", got)
	}
}

func TestLaneReachesWorkerWithItsDeadline(t *testing.T) {
	worker, requests, deadlines := laneWorker(t)
	setupGateway(t, worker.URL, false)
	t.Cleanup(func() { currentModel.Store(nil) })

	before := time.Now()
	for _, body := range []string{`{"texts":["a"],"lane":"bulk"}`, `{"texts":["b"]}`} {
		if rec := postJSON(embedHandler, "/v1/embed", body); rec.Code != http.StatusOK {
			t.Fatalf("%s: %d %s", body, rec.Code, rec.Body.String())
		}
	}
	if rec := postJSON(embedHandler, "/v1/embed", `{"texts":["c"],"lane":"vip"}`); rec.Code != http.StatusBadRequest {
		t.Errorf("unknown lane: %d, want 400", rec.Code)
	}

	got := requests()
	if len(got) != 2 || got[0].Lane != laneBulk || got[1].Lane != laneInteractive {
		t.Fatalf("worker lanes = %+v, want bulk then interactive", got)
	}
	bulkLeft := time.UnixMilli(deadlines()[0]).Sub(before)
	if bulkLeft < 29*time.Second || bulkLeft > 31*time.Second {
		t.Errorf("bulk deadline %v from now, want about 30 s", bulkLeft)
	}
}

func TestLanesHaveSeparateAdmission(t *testing.T) {
	worker, _, _ := laneWorker(t)
	setupGateway(t, worker.URL, false)
	t.Cleanup(func() { currentModel.Store(nil) })
	t.Setenv("ADMISSION_LIMIT", "1")
	t.Setenv("BULK_ADMISSION_LIMIT", "1")
	initAdmission()

	if !tryAcquireAdmission(laneInteractive, 1) {
		t.Fatal("could not fill the interactive lane")
	}
	defer releaseAdmission(laneInteractive, 1)

	if rec := postJSON(embedHandler, "/v1/embed", `{"texts":["x"]}`); rec.Code != http.StatusServiceUnavailable {
		t.Errorf("interactive while its lane is full: %d, want 503", rec.Code)
	}
	if rec := postJSON(embedHandler, "/v1/embed", `{"texts":["x"],"lane":"bulk"}`); rec.Code != http.StatusOK {
		t.Errorf("bulk while interactive is full: %d %s, want 200", rec.Code, rec.Body.String())
	}
}

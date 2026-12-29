package main

import (
	"net/http"
	"testing"

	"github.com/prometheus/client_golang/prometheus/testutil"
)

func TestOutcomeOf(t *testing.T) {
	tests := []struct {
		status int
		code   string
		want   string
	}{
		{200, "", "ok"},
		{503, "overloaded", "rejected"},
		{503, "deadline_exceeded", "deadline"},
		{400, "invalid_input", "invalid"},
		{405, "method_not_allowed", "invalid"},
		{502, "worker_error", "error"},
		{503, "unavailable", "error"},
	}
	for _, tt := range tests {
		if got := outcomeOf(tt.status, tt.code); got != tt.want {
			t.Errorf("outcomeOf(%d, %q) = %q, want %q", tt.status, tt.code, got, tt.want)
		}
	}
}

func TestHandlersRecordSLIMetrics(t *testing.T) {
	ew := newEchoWorker(t)
	setupGateway(t, ew.server.URL, false)
	t.Cleanup(func() { currentModel.Store(nil) })
	count := func(lane, outcome, class string) float64 {
		return testutil.ToFloat64(requestsTotal.WithLabelValues(lane, outcome, class))
	}

	okBefore := count(laneBulk, "ok", "2xx")
	badBefore := count(laneInteractive, "invalid", "4xx")
	rejectedBefore := count(laneInteractive, "rejected", "5xx")

	if rec := postJSON(embedHandler, "/v1/embed", `{"texts":["pump"],"lane":"bulk"}`); rec.Code != http.StatusOK {
		t.Fatalf("bulk request: %d", rec.Code)
	}
	postJSON(embedHandler, "/v1/embed", `{"texts":[]}`)

	t.Setenv("ADMISSION_LIMIT", "1")
	initAdmission()
	if !tryAcquireAdmission(laneInteractive, 1) {
		t.Fatal("could not fill admission")
	}
	postJSON(inferenceHandler, "/v1/inference", `{"text":"pump"}`)
	releaseAdmission(laneInteractive, 1)

	if got := count(laneBulk, "ok", "2xx") - okBefore; got != 1 {
		t.Errorf("bulk ok requests +%v, want +1", got)
	}
	if got := count(laneInteractive, "invalid", "4xx") - badBefore; got != 1 {
		t.Errorf("interactive invalid requests +%v, want +1", got)
	}
	if got := count(laneInteractive, "rejected", "5xx") - rejectedBefore; got != 1 {
		t.Errorf("interactive rejected requests +%v, want +1 (v1 alias counts as interactive)", got)
	}
}

package main

import (
	"context"
	"errors"
	"fmt"
	"net/http"
	"testing"

	"github.com/prometheus/client_golang/prometheus/testutil"
	"google.golang.org/grpc/resolver"
	"google.golang.org/grpc/resolver/manual"
)

func TestWorkerCountScalesInteractiveLimit(t *testing.T) {
	t.Setenv("INTERACTIVE_CAPACITY_RPS", "99.9")
	t.Setenv("ADMISSION_LATENCY_TARGET_MS", "100")
	initAdmission() // 10 texts per worker
	t.Cleanup(initAdmission)

	tests := []struct {
		name      string
		addrs     []string
		err       error
		wantLimit int64
	}{
		{"one worker", []string{"10.0.0.1"}, nil, 10},
		{"four workers", []string{"10.0.0.1", "10.0.0.2", "10.0.0.3", "10.0.0.4"}, nil, 40},
		{"lookup error keeps the last limit", nil, errors.New("no such host"), 40},
		{"no ready workers counts as one", []string{}, nil, 10},
		{"two workers", []string{"10.0.0.1", "10.0.0.2"}, nil, 20},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			lookup := func(context.Context, string) ([]string, error) { return tt.addrs, tt.err }
			refreshWorkerCount(context.Background(), lookup, "worker-headless")

			if got := gates[laneInteractive].limit.Load(); got != tt.wantLimit {
				t.Errorf("interactive limit = %d, want %d", got, tt.wantLimit)
			}
			if got := testutil.ToFloat64(admissionLimit.WithLabelValues(laneInteractive)); got != float64(tt.wantLimit) {
				t.Errorf("inferedge_admission_limit = %v, want %d", got, tt.wantLimit)
			}
			if bulk := gates[laneBulk].limit.Load(); bulk != defaultBulkAdmissionLimit {
				t.Errorf("bulk limit changed to %d", bulk)
			}
		})
	}
}

// Two worker servers behind one name: round_robin must use both. With the
// gRPC default (pick_first) every call would go to the first address.
func TestGRPCRoundRobinSpreadsCalls(t *testing.T) {
	a, b := &fakeGRPCWorker{}, &fakeGRPCWorker{}
	r := manual.NewBuilderWithScheme("inferedgetest")
	r.InitialState(resolver.State{Addresses: []resolver.Address{
		{Addr: startGRPCWorker(t, a)}, {Addr: startGRPCWorker(t, b)},
	}})
	resolver.Register(r)
	useGRPC(t, "inferedgetest:///workers")

	for i := range 20 {
		rec := postJSON(embedHandler, "/v1/embed", fmt.Sprintf(`{"texts":["pump %d"],"deadline_ms":2000}`, i))
		if rec.Code != http.StatusOK {
			t.Fatalf("call %d: status %d: %s", i, rec.Code, rec.Body.String())
		}
	}
	if len(a.lanes) < 5 || len(b.lanes) < 5 {
		t.Errorf("calls per worker = %d and %d, want both to get a share of 20", len(a.lanes), len(b.lanes))
	}
}

// Offered load counts admitted and rejected texts alike, so KEDA sees demand
// even when the gate is full.
func TestOfferedTextsCountsAdmittedAndRejected(t *testing.T) {
	t.Setenv("ADMISSION_LIMIT", "3")
	initAdmission()
	t.Cleanup(initAdmission)
	before := testutil.ToFloat64(offeredTexts.WithLabelValues(laneInteractive))

	if !tryAcquireAdmission(laneInteractive, 3) {
		t.Fatal("3 texts under a limit of 3 were rejected")
	}
	if tryAcquireAdmission(laneInteractive, 2) {
		t.Fatal("2 more texts were admitted over the limit")
	}
	releaseAdmission(laneInteractive, 3)

	if got := testutil.ToFloat64(offeredTexts.WithLabelValues(laneInteractive)) - before; got != 5 {
		t.Errorf("offered texts grew by %v, want 5 (3 admitted + 2 rejected)", got)
	}
}

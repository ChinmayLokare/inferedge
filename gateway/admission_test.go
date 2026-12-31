package main

import (
	"sync/atomic"
	"testing"

	"github.com/prometheus/client_golang/prometheus/testutil"
)

func TestLittlesLaw(t *testing.T) {
	tests := []struct {
		rps    float64
		target int
		want   int64
	}{
		{30, 200, 6},
		{35.5, 200, 8}, // 7.1 rounds up
		{43.5, 500, 22},
		{1, 10, 1}, // never below 1
	}
	for _, tt := range tests {
		if got := littlesLaw(tt.rps, tt.target); got != tt.want {
			t.Errorf("littlesLaw(%v, %d) = %d, want %d", tt.rps, tt.target, got, tt.want)
		}
	}
}

func TestInitAdmissionLimit(t *testing.T) {
	tests := []struct {
		name                  string
		rps, target, override string
		want                  int64
	}{
		{"defaults: 30 RPS x 100 ms", "", "", "", 3},
		{"measured capacity", "40", "", "", 4},
		{"latency target", "40", "500", "", 20},
		{"override wins", "40", "500", "3", 3},
		{"bad capacity falls back to default", "abc", "", "", 3},
		{"negative capacity falls back to default", "-5", "", "", 3},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			t.Setenv("INTERACTIVE_CAPACITY_RPS", tt.rps)
			t.Setenv("ADMISSION_LATENCY_TARGET_MS", tt.target)
			t.Setenv("ADMISSION_LIMIT", tt.override)
			initAdmission()

			if gates[laneInteractive].limit.Load() != tt.want {
				t.Errorf("limit = %d, want %d", gates[laneInteractive].limit.Load(), tt.want)
			}
			if got := testutil.ToFloat64(admissionLimit.WithLabelValues(laneInteractive)); got != float64(tt.want) {
				t.Errorf("inferedge_admission_limit = %v, want %d", got, tt.want)
			}
		})
	}
}

func TestAdmissionCountsTexts(t *testing.T) {
	g := newGate("test", 4)

	steps := []struct {
		action string
		n      int64
		want   bool
	}{
		{"acquire", 3, true},
		{"acquire", 2, false}, // 3 + 2 > 4: rejected at once, no waiting
		{"acquire", 1, true},  // exactly at the limit
		{"acquire", 1, false},
		{"release", 3, true},
		{"acquire", 2, true}, // freed room is reused
		{"release", 3, true},
		{"acquire", 9, true}, // larger than the limit, but nothing in flight
		{"acquire", 1, false},
		{"release", 9, true},
	}
	for i, step := range steps {
		switch step.action {
		case "acquire":
			if got := g.tryAcquire(step.n); got != step.want {
				t.Fatalf("step %d: tryAcquire(%d) = %v, want %v (in flight %d)", i, step.n, got, step.want, g.inFlight.Load())
			}
		case "release":
			g.release(step.n)
		}
	}
	if g.inFlight.Load() != 0 {
		t.Errorf("in flight = %d after releasing everything, want 0", g.inFlight.Load())
	}
}

func TestAdmissionIsSafeUnderConcurrency(t *testing.T) {
	g := newGate("test", 5)
	done := make(chan bool)
	var violations atomic.Int64
	for range 200 {
		go func() {
			ok := g.tryAcquire(1)
			if ok {
				if g.inFlight.Load() > 5 {
					violations.Add(1)
				}
				g.release(1)
			}
			done <- ok
		}()
	}
	for range 200 {
		<-done
	}
	if violations.Load() != 0 || g.inFlight.Load() != 0 {
		t.Errorf("%d times over the limit of 5; %d left in flight at the end", violations.Load(), g.inFlight.Load())
	}
}

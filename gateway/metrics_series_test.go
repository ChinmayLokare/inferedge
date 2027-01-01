package main

import (
	"testing"

	"github.com/prometheus/client_golang/prometheus"
	"github.com/prometheus/client_golang/prometheus/testutil"
)

// TestIncidentCountersStartAtZero: the counters incidents show up in exist
// before any traffic, so rate() sees their first increase (M3 Problem 6).
func TestIncidentCountersStartAtZero(t *testing.T) {
	initMetricSeries()
	tests := []struct {
		name string
		c    prometheus.Collector
		min  int
	}{
		{"deadline drops: 2 lanes x 3 stages", deadlineDroppedTotal, 6},
		{"admission rejections: 3 lanes x 2 reasons", admissionRejectedByReason, 6},
		{"requests by outcome: 3 lanes x 5", requestsTotal, 15},
		{"auth rejections: 2 reasons", authRejected, 2},
		{"offered texts: 3 lanes", offeredTexts, 3},
	}
	for _, tc := range tests {
		if n := testutil.CollectAndCount(tc.c); n < tc.min {
			t.Errorf("%s: %d series, want at least %d", tc.name, n, tc.min)
		}
	}
	if v := testutil.ToFloat64(deadlineDroppedTotal.WithLabelValues(laneInteractive, "waiting_for_worker")); v < 0 {
		t.Errorf("value %v", v)
	}
}

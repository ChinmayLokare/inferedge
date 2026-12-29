package main

import (
	"encoding/json"
	"testing"
)

func TestWithV1Embedding(t *testing.T) {
	tests := []struct {
		name, in  string
		wantV1    bool
		wantCount int
	}{
		{"one text gets the v1 field", `{"embeddings":[[1,2]]}`, true, 1},
		{"several texts don't", `{"embeddings":[[1],[2]]}`, false, 2},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			var out map[string]json.RawMessage
			if err := json.Unmarshal(withV1Embedding(tt.in), &out); err != nil {
				t.Fatal(err)
			}
			if _, ok := out["embedding"]; ok != tt.wantV1 {
				t.Errorf("embedding present = %v, want %v (%v)", ok, tt.wantV1, out)
			}
		})
	}
	if got := string(withV1Embedding("not json")); got != "not json" {
		t.Errorf("bad JSON should pass through, got %q", got)
	}
}

func TestAtoiOrZero(t *testing.T) {
	for in, want := range map[string]int{"0": 0, "3": 3, "12": 12, "": 0, "x": 0, "-1": 0} {
		if got := atoiOrZero(in); got != want {
			t.Errorf("atoiOrZero(%q) = %d, want %d", in, got, want)
		}
	}
}

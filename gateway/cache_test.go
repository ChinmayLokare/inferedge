package main

import (
	"context"
	"math"
	"strings"
	"testing"
)

var testModel = modelInfo{Name: "test-model", Version: "v1", Normalization: "lowercase_collapse_whitespace"}

func TestNormalizers(t *testing.T) {
	tests := []struct {
		rule string
		in   string
		want string
	}{
		{"lowercase_collapse_whitespace", "pump pressure dropped", "pump pressure dropped"},
		{"lowercase_collapse_whitespace", "Pump Pressure DROPPED", "pump pressure dropped"},
		{"lowercase_collapse_whitespace", "  pump   pressure \t dropped\n", "pump pressure dropped"},
		{"lowercase_collapse_whitespace", "   ", ""},
		{"collapse_whitespace", "  Pump   Pressure ", "Pump Pressure"},
	}

	for _, tt := range tests {
		t.Run(tt.rule+"/"+tt.in, func(t *testing.T) {
			if got := normalizers[tt.rule](tt.in); got != tt.want {
				t.Errorf("%s(%q) = %q, want %q", tt.rule, tt.in, got, tt.want)
			}
		})
	}
}

func TestCacheKey(t *testing.T) {
	cased := modelInfo{Name: "cased-model", Version: "v1", Normalization: "collapse_whitespace"}
	v2 := testModel
	v2.Version = "v2"

	tests := []struct {
		name    string
		ma      modelInfo
		a       string
		mb      modelInfo
		b       string
		sameKey bool
	}{
		{"same text", testModel, "pump pressure", testModel, "pump pressure", true},
		{"case and spacing, uncased model", testModel, "Pump  Pressure", testModel, " pump pressure ", true},
		{"case matters for a cased model", cased, "Pump Pressure", cased, "pump pressure", false},
		{"different text", testModel, "pump pressure", testModel, "fan failure", false},
		{"different version", testModel, "pump pressure", v2, "pump pressure", false},
	}

	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			ka, okA := cacheKey(tt.ma, tt.a)
			kb, okB := cacheKey(tt.mb, tt.b)
			if !okA || !okB {
				t.Fatalf("cacheKey refused a valid model: %v %v", okA, okB)
			}
			if (ka == kb) != tt.sameKey {
				t.Errorf("keys %s and %s, want same=%v", ka, kb, tt.sameKey)
			}
		})
	}
}

func TestCacheKeyFormat(t *testing.T) {
	key, ok := cacheKey(testModel, "Pump pressure dropped below threshold")
	if !ok {
		t.Fatal("cacheKey refused a valid model")
	}

	prefix := "cache:test-model:v1:"
	if !strings.HasPrefix(key, prefix) || len(key) != len(prefix)+64 {
		t.Errorf("key = %q, want %s<64 hex chars>", key, prefix)
	}
}

func TestCacheKeyRefusesBadModelInfo(t *testing.T) {
	tests := []struct {
		name string
		m    modelInfo
	}{
		{"unknown normalization", modelInfo{"m", "v1", "stem_words"}},
		{"empty normalization (old worker)", modelInfo{"m", "v1", ""}},
		{"empty name", modelInfo{"", "v1", "collapse_whitespace"}},
		{"empty version", modelInfo{"m", "", "collapse_whitespace"}},
		{"colon in name", modelInfo{"a:b", "v1", "collapse_whitespace"}},
		{"space in version", modelInfo{"m", "v 1", "collapse_whitespace"}},
	}

	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			if key, ok := cacheKey(tt.m, "pump"); ok {
				t.Errorf("cacheKey(%+v) = %q, want refused", tt.m, key)
			}
		})
	}
}

func TestEmbeddingRoundTrip(t *testing.T) {
	// Values that float32 holds exactly come back unchanged.
	in := []float64{0.25, -0.5, 0.125, 0, float64(float32(-0.05241018))}
	buf := encodeEmbedding(in)

	if len(buf) != 4*len(in) {
		t.Fatalf("encoded %d bytes, want %d", len(buf), 4*len(in))
	}

	out, err := decodeEmbedding(buf)
	if err != nil {
		t.Fatalf("decode: %v", err)
	}
	for i := range in {
		if out[i] != in[i] {
			t.Errorf("value %d: got %v, want %v", i, out[i], in[i])
		}
	}

	// A float64 that float32 can't hold is rounded to the nearest float32.
	out, _ = decodeEmbedding(encodeEmbedding([]float64{0.1}))
	if out[0] != float64(float32(0.1)) || math.Abs(out[0]-0.1) > 1e-8 {
		t.Errorf("0.1 round-tripped to %v", out[0])
	}
}

func TestEmbeddingIsLittleEndian(t *testing.T) {
	// 1.0 as float32 is 0x3F800000; little-endian puts the low byte first.
	buf := encodeEmbedding([]float64{1.0})
	want := []byte{0x00, 0x00, 0x80, 0x3F}
	if string(buf) != string(want) {
		t.Errorf("encode(1.0) = % x, want % x", buf, want)
	}
}

func TestDecodeEmbeddingRejectsBadLength(t *testing.T) {
	for _, n := range []int{0, 1, 3, 5} {
		if _, err := decodeEmbedding(make([]byte, n)); err == nil {
			t.Errorf("decode of %d bytes succeeded, want error", n)
		}
	}
}

func TestLookupCacheSkipsUntilModelKnown(t *testing.T) {
	currentModel.Store(nil)
	t.Cleanup(func() { currentModel.Store(nil) })

	// No Redis needed: with no model known, lookup must not touch Redis.
	if _, hit := lookupCache(context.Background(), "pump"); hit {
		t.Error("lookup hit before any worker reported its model")
	}
}

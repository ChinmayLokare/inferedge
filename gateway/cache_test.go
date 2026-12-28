package main

import (
	"strings"
	"testing"
)

func TestNormalizeText(t *testing.T) {
	tests := []struct {
		name string
		in   string
		want string
	}{
		{"already normal", "pump pressure dropped", "pump pressure dropped"},
		{"lowercases", "Pump Pressure DROPPED", "pump pressure dropped"},
		{"trims ends", "  pump pressure  ", "pump pressure"},
		{"collapses inner spaces", "pump   pressure \t dropped", "pump pressure dropped"},
		{"newlines are whitespace", "pump\npressure", "pump pressure"},
		{"empty", "", ""},
		{"only spaces", "   ", ""},
	}

	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			if got := normalizeText(tt.in); got != tt.want {
				t.Errorf("normalizeText(%q) = %q, want %q", tt.in, got, tt.want)
			}
		})
	}
}

func TestCacheKey(t *testing.T) {
	tests := []struct {
		name    string
		a, b    string
		sameKey bool
	}{
		{"same text", "pump pressure", "pump pressure", true},
		{"differs only by case and spacing", "Pump  Pressure", " pump pressure ", true},
		{"different text", "pump pressure", "fan failure", false},
	}

	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			ka, kb := cacheKey(tt.a), cacheKey(tt.b)

			if (ka == kb) != tt.sameKey {
				t.Errorf("cacheKey(%q)=%s, cacheKey(%q)=%s, want same=%v", tt.a, ka, tt.b, kb, tt.sameKey)
			}

			// v1 format: "cache:" + 64 hex chars of SHA-256.
			if !strings.HasPrefix(ka, "cache:") || len(ka) != len("cache:")+64 {
				t.Errorf("cacheKey(%q) = %q, want cache:<sha256 hex>", tt.a, ka)
			}
		})
	}
}

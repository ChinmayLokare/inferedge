package main

import (
	"os"
	"testing"
)

// TestMain makes the gateway serve the made-up model the fake workers report.
func TestMain(m *testing.M) {
	_ = os.Setenv("DEFAULT_MODEL", "test-model")
	defaultModel = "test-model"
	os.Exit(m.Run())
}

package main

// Priority lanes (design.md section 7.3). Each lane has its own default
// deadline and admission limit; the worker keeps a queue per lane and
// serves interactive first without starving bulk.

import (
	"fmt"
	"net/http"
)

const (
	laneInteractive = "interactive"
	laneBulk        = "bulk"
)

// resolveLane returns the request's lane; empty means interactive.
func resolveLane(requested string) (string, *apiError) {
	switch requested {
	case "", laneInteractive:
		return laneInteractive, nil
	case laneBulk:
		return laneBulk, nil
	}
	return "", &apiError{http.StatusBadRequest, "invalid_input",
		fmt.Sprintf("lane must be %q or %q, got %q", laneInteractive, laneBulk, requested)}
}

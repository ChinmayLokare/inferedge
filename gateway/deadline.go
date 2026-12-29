package main

// Request deadlines (design.md section 7.2). Every request gets one, from
// deadline_ms or DEFAULT_DEADLINE_MS. It bounds everything the gateway does
// for the request, and travels to the worker as X-Deadline-Unix-Ms (absolute
// wall-clock milliseconds) so the worker can drop work nobody waits for.

import (
	"fmt"
	"net/http"
	"time"
)

const (
	deadlineHeader = "X-Deadline-Unix-Ms"

	defaultDeadlineMS     = 500   // interactive lane default
	defaultBulkDeadlineMS = 30000 // bulk lane default
	defaultMaxDeadlineMS  = 30000 // longest deadline a client may ask for
	// Don't call the worker with less time left than this. A first guess:
	// one unbatched inference took about 15 to 30 ms at 10 RPS (median of
	// p50s, bench/reports/m1-step4-embed-api.md). Step 6 measures it properly.
	defaultMinForwardMS = 10
)

var (
	defaultDeadline     = defaultDeadlineMS * time.Millisecond
	bulkDefaultDeadline = defaultBulkDeadlineMS * time.Millisecond
	maxDeadline         = defaultMaxDeadlineMS * time.Millisecond
	minForward          = defaultMinForwardMS * time.Millisecond
)

func initDeadlines() {
	defaultDeadline = time.Duration(envInt("DEFAULT_DEADLINE_MS", defaultDeadlineMS)) * time.Millisecond
	bulkDefaultDeadline = time.Duration(envInt("BULK_DEFAULT_DEADLINE_MS", defaultBulkDeadlineMS)) * time.Millisecond
	maxDeadline = time.Duration(envInt("MAX_DEADLINE_MS", defaultMaxDeadlineMS)) * time.Millisecond
	minForward = time.Duration(envInt("MIN_FORWARD_MS", defaultMinForwardMS)) * time.Millisecond
}

// resolveDeadline returns the time budget for a request: deadline_ms if
// given (1 ms to MAX_DEADLINE_MS), else the lane's default.
func resolveDeadline(lane string, deadlineMS *int) (time.Duration, *apiError) {
	if deadlineMS == nil {
		if lane == laneBulk {
			return bulkDefaultDeadline, nil
		}
		return defaultDeadline, nil
	}
	budget := time.Duration(*deadlineMS) * time.Millisecond
	if *deadlineMS < 1 || budget > maxDeadline {
		return 0, &apiError{http.StatusBadRequest, "invalid_input",
			fmt.Sprintf("deadline_ms must be 1 to %d, got %d", maxDeadline.Milliseconds(), *deadlineMS)}
	}
	return budget, nil
}

// deadlineError counts a request dropped for its deadline at the given
// stage and returns the 503 for it.
//
// stage: before_send (too little time left to call the worker),
// waiting_for_worker (the deadline passed during the call),
// worker (the worker dropped it from its queue).
func deadlineError(lane, stage string) *apiError {
	deadlineDroppedTotal.WithLabelValues(lane, stage).Inc()
	return &apiError{http.StatusServiceUnavailable, "deadline_exceeded",
		"the request's deadline passed before it could be answered"}
}

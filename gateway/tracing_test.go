package main

import (
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync"
	"testing"

	"go.opentelemetry.io/otel"
	sdktrace "go.opentelemetry.io/otel/sdk/trace"
	"go.opentelemetry.io/otel/sdk/trace/tracetest"
)

func TestTraceReachesWorkerAndRequestIDIsTheTraceID(t *testing.T) {
	recorder := tracetest.NewSpanRecorder()
	provider := sdktrace.NewTracerProvider(sdktrace.WithSpanProcessor(recorder))
	previous := otel.GetTracerProvider()
	otel.SetTracerProvider(provider)
	t.Cleanup(func() { otel.SetTracerProvider(previous) })
	_ = initTracing(t.Context()) // no endpoint: sets the propagator only

	var mu sync.Mutex
	var traceparent string
	worker := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		mu.Lock()
		traceparent = r.Header.Get("traceparent")
		mu.Unlock()
		writeJSON(w, http.StatusOK, WorkerResponse{
			Results: []WorkerResult{{Embedding: []float64{1}}},
			Model:   "test-model", ModelVersion: "v1", Normalization: "collapse_whitespace",
		})
	}))
	t.Cleanup(worker.Close)
	setupGateway(t, worker.URL, false) // initHTTP wraps the client transport
	t.Cleanup(func() { currentModel.Store(nil) })

	handler := traced("/v1/embed", embedHandler)
	rec := httptest.NewRecorder()
	handler.ServeHTTP(rec, httptest.NewRequest(http.MethodPost, "/v1/embed",
		strings.NewReader(`{"texts":["Pump pressure dropped below threshold"]}`)))

	if rec.Code != http.StatusOK {
		t.Fatalf("status %d: %s", rec.Code, rec.Body.String())
	}
	var resp EmbedResponse
	_ = json.Unmarshal(rec.Body.Bytes(), &resp)

	// traceparent: 00-<32 hex trace id>-<16 hex span id>-<flags>
	parts := strings.Split(traceparent, "-")
	if len(parts) != 4 || len(parts[1]) != 32 {
		t.Fatalf("worker got traceparent %q, want a W3C trace context", traceparent)
	}
	if resp.RequestID != parts[1] {
		t.Errorf("request_id = %q, want the trace ID %q", resp.RequestID, parts[1])
	}

	spans := recorder.Ended()
	if len(spans) < 2 {
		t.Fatalf("recorded %d spans, want a server span and a client span", len(spans))
	}
	for _, span := range spans {
		if span.SpanContext().TraceID().String() != parts[1] {
			t.Errorf("span %q is in trace %s, want %s", span.Name(), span.SpanContext().TraceID(), parts[1])
		}
	}
}

func TestRequestIDWithoutTracingIsRandom(t *testing.T) {
	id := requestIDFrom(t.Context())
	if len(id) != 16 {
		t.Errorf("request_id %q, want 16 hex characters", id)
	}
}

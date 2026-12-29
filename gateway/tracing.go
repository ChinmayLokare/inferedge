package main

// Tracing (design.md section 7.10): OpenTelemetry, exported over OTLP/HTTP
// to Jaeger. Off unless OTEL_EXPORTER_OTLP_ENDPOINT is set; then every
// request gets a server span, the worker call a client span, and the W3C
// traceparent header carries the trace into the worker. The request_id in
// responses is the trace ID, so a response can be looked up in Jaeger.

import (
	"context"
	"fmt"
	"net/http"
	"os"
	"strconv"

	"go.opentelemetry.io/contrib/instrumentation/net/http/otelhttp"
	"go.opentelemetry.io/otel"
	"go.opentelemetry.io/otel/attribute"
	"go.opentelemetry.io/otel/exporters/otlp/otlptrace/otlptracehttp"
	"go.opentelemetry.io/otel/propagation"
	"go.opentelemetry.io/otel/sdk/resource"
	sdktrace "go.opentelemetry.io/otel/sdk/trace"
	"go.opentelemetry.io/otel/trace"
)

// initTracing installs a tracer provider when an OTLP endpoint is
// configured and returns its shutdown function (a no-op otherwise).
func initTracing(ctx context.Context) func(context.Context) error {
	otel.SetTextMapPropagator(propagation.TraceContext{})

	if os.Getenv("OTEL_EXPORTER_OTLP_ENDPOINT") == "" {
		fmt.Println("tracing: off (OTEL_EXPORTER_OTLP_ENDPOINT not set)")
		return func(context.Context) error { return nil }
	}

	exporter, err := otlptracehttp.New(ctx) // reads OTEL_EXPORTER_OTLP_ENDPOINT
	if err != nil {
		fmt.Printf("tracing: off, exporter failed: %v\n", err)
		return func(context.Context) error { return nil }
	}

	ratio := 1.0
	if value, err := strconv.ParseFloat(os.Getenv("TRACE_SAMPLE_RATIO"), 64); err == nil && value >= 0 && value <= 1 {
		ratio = value
	}

	provider := sdktrace.NewTracerProvider(
		sdktrace.WithBatcher(exporter),
		sdktrace.WithResource(resource.NewSchemaless(attribute.String("service.name", "inferedge-gateway"))),
		sdktrace.WithSampler(sdktrace.ParentBased(sdktrace.TraceIDRatioBased(ratio))),
	)
	otel.SetTracerProvider(provider)
	fmt.Printf("tracing: on, sample ratio %.2f\n", ratio)
	return provider.Shutdown
}

// traced wraps a handler in a server span named after its route.
func traced(route string, handler http.HandlerFunc) http.Handler {
	return otelhttp.NewHandler(handler, route)
}

// tracedTransport injects traceparent into worker calls and records client spans.
func tracedTransport(base http.RoundTripper) http.RoundTripper {
	return otelhttp.NewTransport(base)
}

// requestIDFrom returns the trace ID when the request is traced, so the
// request_id in a response finds its trace; otherwise a random ID.
func requestIDFrom(ctx context.Context) string {
	if sc := trace.SpanContextFromContext(ctx); sc.HasTraceID() {
		return sc.TraceID().String()
	}
	return newRequestID()
}

// annotate adds attributes to the request's current span (no-op untraced).
func annotate(ctx context.Context, attrs ...attribute.KeyValue) {
	trace.SpanFromContext(ctx).SetAttributes(attrs...)
}

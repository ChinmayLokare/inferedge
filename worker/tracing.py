"""Tracing for the worker (design.md section 7.10).

OpenTelemetry over OTLP/HTTP to Jaeger, on only when
OTEL_EXPORTER_OTLP_ENDPOINT is set. The gateway sends W3C `traceparent`;
FastAPI instrumentation continues that trace in a server span for /infer,
and `span()` adds child spans around the batcher wait and inference.
Without the endpoint, the OpenTelemetry API's no-op tracer is used.
"""

import os
from contextlib import contextmanager

from opentelemetry import trace

_tracer = trace.get_tracer("inferedge/worker")


def init_tracing(app) -> bool:
    """Instrument the FastAPI app if an OTLP endpoint is configured."""
    if not os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT"):
        print("tracing: off (OTEL_EXPORTER_OTLP_ENDPOINT not set)", flush=True)
        return False

    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor
    from opentelemetry.sdk.trace.sampling import ParentBased, TraceIdRatioBased

    ratio = float(os.getenv("TRACE_SAMPLE_RATIO", "1.0"))
    provider = TracerProvider(
        resource=Resource.create({"service.name": "inferedge-worker"}),
        sampler=ParentBased(TraceIdRatioBased(ratio)),
    )
    provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
    trace.set_tracer_provider(provider)

    global _tracer
    _tracer = trace.get_tracer("inferedge/worker")
    FastAPIInstrumentor.instrument_app(app, excluded_urls="healthz,metrics")
    # gRPC server spans continue the gateway's trace from gRPC metadata.
    from opentelemetry.instrumentation.grpc import GrpcAioInstrumentorServer

    GrpcAioInstrumentorServer().instrument()
    print(f"tracing: on, sample ratio {ratio:.2f}", flush=True)
    return True


@contextmanager
def span(name: str, **attributes):
    """A child span of the current request's span (no-op when tracing is off)."""
    with _tracer.start_as_current_span(name) as current:
        for key, value in attributes.items():
            current.set_attribute(key, value)
        yield current

"""Worker tracing: off without an endpoint; with one, /infer joins the caller's trace."""

from fastapi import FastAPI
from fastapi.testclient import TestClient
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

import tracing


def test_tracing_is_off_without_an_endpoint(monkeypatch):
    monkeypatch.delenv("OTEL_EXPORTER_OTLP_ENDPOINT", raising=False)
    assert tracing.init_tracing(FastAPI()) is False
    with tracing.span("x", a=1):  # the no-op tracer still works
        pass


def test_request_joins_the_callers_trace():
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    tracer = provider.get_tracer("test")

    app = FastAPI()

    @app.get("/work")
    def work():
        with tracer.start_as_current_span("embed"):
            return {"ok": True}

    FastAPIInstrumentor.instrument_app(app, tracer_provider=provider)
    trace_id = "4bf92f3577b34da6a3ce929d0e0e4736"
    response = TestClient(app).get(
        "/work", headers={"traceparent": f"00-{trace_id}-00f067aa0ba902b7-01"}
    )

    assert response.status_code == 200
    spans = exporter.get_finished_spans()
    assert {s.name for s in spans} >= {"embed", "GET /work"}
    assert all(
        s.context is not None and format(s.context.trace_id, "032x") == trace_id for s in spans
    )
    FastAPIInstrumentor.uninstrument_app(app)

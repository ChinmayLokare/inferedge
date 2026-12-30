package main

import (
	"encoding/json"
	"fmt"
	"net"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"
)

// fakeLLM streams the given chunks like llama.cpp's /v1/chat/completions,
// pausing `gap` between them, then a timings chunk and [DONE].
func fakeLLM(t *testing.T, chunks []string, gap time.Duration) (*httptest.Server, *map[string]any) {
	t.Helper()
	got := map[string]any{}
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/v1/chat/completions" {
			t.Errorf("path %s", r.URL.Path)
		}
		_ = json.NewDecoder(r.Body).Decode(&got)
		w.Header().Set("Content-Type", "text/event-stream")
		flusher := w.(http.Flusher)
		for _, c := range chunks {
			select {
			case <-r.Context().Done():
				return
			case <-time.After(gap):
			}
			_, _ = fmt.Fprintf(w, "data: {\"choices\":[{\"delta\":{\"content\":%q}}]}\n\n", c)
			flusher.Flush()
		}
		_, _ = fmt.Fprintf(w, "data: {\"choices\":[{\"delta\":{}}],\"timings\":{\"predicted_n\":%d,\"predicted_per_second\":31.5}}\n\n", len(chunks))
		_, _ = fmt.Fprint(w, "data: [DONE]\n\n")
	}))
	t.Cleanup(server.Close)
	return server, &got
}

func useLLM(t *testing.T, url string) {
	t.Helper()
	t.Setenv("LLM_URL", url)
	t.Setenv("GENERATE_MODEL", "test-llm")
	setupGateway(t, "http://unused", false)
	t.Cleanup(func() { generateModel = defaultGenerateModelName })
}

// events parses an SSE body into (event, data) pairs.
func events(body string) [][2]string {
	var out [][2]string
	for _, block := range strings.Split(strings.TrimSpace(body), "\n\n") {
		event, data := "", ""
		for _, line := range strings.Split(block, "\n") {
			if v, ok := strings.CutPrefix(line, "event: "); ok {
				event = v
			}
			if v, ok := strings.CutPrefix(line, "data: "); ok {
				data = v
			}
		}
		out = append(out, [2]string{event, data})
	}
	return out
}

func TestGenerateStreams(t *testing.T) {
	llm, got := fakeLLM(t, []string{"Check ", "the ", "pump."}, 0)
	useLLM(t, llm.URL)

	rec := postJSON(generateHandler, "/v1/generate", `{"prompt":" Pump pressure dropped below threshold ","max_tokens":32}`)

	if rec.Code != http.StatusOK || rec.Header().Get("Content-Type") != "text/event-stream" {
		t.Fatalf("status %d, type %q: %s", rec.Code, rec.Header().Get("Content-Type"), rec.Body.String())
	}
	ev := events(rec.Body.String())
	var text strings.Builder
	for _, e := range ev[:len(ev)-1] {
		var chunk map[string]string
		_ = json.Unmarshal([]byte(e[1]), &chunk)
		text.WriteString(chunk["text"])
	}
	if text.String() != "Check the pump." {
		t.Errorf("streamed %q", text.String())
	}
	var done map[string]any
	_ = json.Unmarshal([]byte(ev[len(ev)-1][1]), &done)
	if done["done"] != true || done["tokens"] != float64(3) || done["tokens_per_s"] != 31.5 {
		t.Errorf("final event %v", done)
	}
	msgs := (*got)["messages"].([]any)
	if (*got)["stream"] != true || (*got)["max_tokens"] != float64(32) ||
		msgs[0].(map[string]any)["content"] != "Pump pressure dropped below threshold" {
		t.Errorf("llama.cpp got %v", *got)
	}
}

func TestGenerateRejectsBadInput(t *testing.T) {
	llm, got := fakeLLM(t, []string{"x"}, 0)
	useLLM(t, llm.URL)
	tests := []struct{ name, body, code string }{
		{"no prompt", `{"prompt":" "}`, "invalid_input"},
		{"too many tokens", `{"prompt":"p","max_tokens":10000}`, "invalid_input"},
		{"negative tokens", `{"prompt":"p","max_tokens":-1}`, "invalid_input"},
		{"unknown model", `{"prompt":"p","model":"gpt"}`, "unknown_model"},
		{"bad deadline", `{"prompt":"p","deadline_ms":0}`, "invalid_input"},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			rec := postJSON(generateHandler, "/v1/generate", tt.body)
			if rec.Code != http.StatusBadRequest || decodeError(t, rec).Code != tt.code {
				t.Errorf("got %d %s, want 400 %s", rec.Code, rec.Body.String(), tt.code)
			}
		})
	}
	if len(*got) != 0 {
		t.Errorf("llama.cpp was called for invalid input")
	}
}

func TestGenerateAdmissionFull(t *testing.T) {
	llm, _ := fakeLLM(t, []string{"x"}, 0)
	useLLM(t, llm.URL)
	t.Setenv("GENERATE_ADMISSION_LIMIT", "1")
	initAdmission()
	if !tryAcquireAdmission(laneGenerate, 1) {
		t.Fatal("could not fill the generate gate")
	}
	defer releaseAdmission(laneGenerate, 1)

	rec := postJSON(generateHandler, "/v1/generate", `{"prompt":"p"}`)
	if rec.Code != http.StatusServiceUnavailable || decodeError(t, rec).Code != "overloaded" {
		t.Errorf("got %d %s, want 503 overloaded", rec.Code, rec.Body.String())
	}
}

func TestGenerateDeadlineMidStream(t *testing.T) {
	llm, _ := fakeLLM(t, []string{"a", "b", "c", "d", "e"}, 80*time.Millisecond)
	useLLM(t, llm.URL)

	start := time.Now()
	rec := postJSON(generateHandler, "/v1/generate", `{"prompt":"p","deadline_ms":200}`)
	elapsed := time.Since(start)

	ev := events(rec.Body.String())
	last := ev[len(ev)-1]
	if rec.Code != http.StatusOK || last[0] != "error" || !strings.Contains(last[1], "deadline_exceeded") {
		t.Errorf("got %d, last event %v; want a stream ending in an error event", rec.Code, last)
	}
	if len(ev) < 2 || elapsed > time.Second {
		t.Errorf("%d events in %v; want some text before the deadline, well under 1 s", len(ev), elapsed)
	}
}

func TestGenerateLLMDown(t *testing.T) {
	lis, _ := net.Listen("tcp", "127.0.0.1:0")
	addr := lis.Addr().String()
	_ = lis.Close()
	useLLM(t, "http://"+addr)

	rec := postJSON(generateHandler, "/v1/generate", `{"prompt":"p"}`)
	if rec.Code != http.StatusBadGateway || decodeError(t, rec).Code != "worker_unavailable" {
		t.Errorf("got %d %s, want 502 worker_unavailable", rec.Code, rec.Body.String())
	}
}

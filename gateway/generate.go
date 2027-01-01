package main

// POST /v1/generate (design.md sections 7.1 and 7.7, M2 step 7): text
// generation with a small LLM served by llama.cpp, streamed to the client as
// server-sent events. The gateway proxies llama.cpp's OpenAI-compatible
// /v1/chat/completions with stream=true. The request's deadline bounds the
// whole stream; when it passes or the client goes away, the upstream request
// is cancelled and llama.cpp stops generating.
//
// Events: `data: {"text": "..."}` per chunk, then
// `data: {"done": true, "tokens": n, "first_token_ms": t, "tokens_per_s": r}`.
// Errors before the first byte use the normal JSON error format; an error
// after streaming started is sent as `event: error` with the same body.

import (
	"bufio"
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"os"
	"strings"
	"time"

	"github.com/prometheus/client_golang/prometheus"
)

const (
	laneGenerate              = "generate"
	defaultGenerateDeadlineMS = 30000
	defaultGenerateMaxTokens  = 256 // largest max_tokens a client may ask for
	requestedTokensIfUnset    = 128
	defaultGenerateAdmission  = 4 // concurrent streams; llama.cpp runs with 4 slots
	defaultGenerateModelName  = "smollm2-360m-instruct-q8"
	llmResponseHeaderTimeout  = 10 * time.Second
)

var (
	generateDeadline  = defaultGenerateDeadlineMS * time.Millisecond
	generateMaxTokens = defaultGenerateMaxTokens
	generateModel     = defaultGenerateModelName
	llmClient         *http.Client

	generateFirstToken = prometheus.NewHistogram(prometheus.HistogramOpts{
		Name:    "inferedge_generate_first_token_seconds",
		Help:    "Time from request to the first generated token",
		Buckets: []float64{0.05, 0.1, 0.2, 0.5, 1, 2, 5, 10},
	})
	generateTokensTotal = prometheus.NewCounter(prometheus.CounterOpts{
		Name: "inferedge_generate_tokens_total",
		Help: "Tokens generated and streamed to clients",
	})
)

type GenerateRequest struct {
	Prompt     string `json:"prompt"`
	MaxTokens  int    `json:"max_tokens"`
	Model      string `json:"model"`
	DeadlineMS *int   `json:"deadline_ms"`
}

func initGenerate() {
	generateDeadline = time.Duration(envInt("GENERATE_DEFAULT_DEADLINE_MS", defaultGenerateDeadlineMS)) * time.Millisecond
	generateMaxTokens = envInt("GENERATE_MAX_TOKENS", defaultGenerateMaxTokens)
	if name := os.Getenv("GENERATE_MODEL"); name != "" {
		generateModel = name
	}
	transport := http.DefaultTransport.(*http.Transport).Clone()
	transport.ResponseHeaderTimeout = llmResponseHeaderTimeout
	// No overall timeout: the request's context deadline ends the stream.
	llmClient = &http.Client{Transport: tracedTransport(transport)}
}

func llmURL() string {
	if url := os.Getenv("LLM_URL"); url != "" {
		return url
	}
	return "http://localhost:8090"
}

func generateHandler(w http.ResponseWriter, r *http.Request) {
	obs, w := observe(w, laneGenerate)
	defer obs.done()

	if r.Method != http.MethodPost {
		writeJSONError(w, http.StatusMethodNotAllowed, "method not allowed")
		return
	}
	var request GenerateRequest
	if err := decodeJSONBody(w, r, &request); err != nil {
		writeDecodeError(w, err)
		return
	}

	prompt := strings.TrimSpace(request.Prompt)
	maxTokens := request.MaxTokens
	if maxTokens == 0 {
		maxTokens = requestedTokensIfUnset
	}
	budget := generateDeadline
	var apiErr *apiError
	switch {
	case prompt == "":
		apiErr = &apiError{http.StatusBadRequest, "invalid_input", "prompt is required"}
	case len(prompt) > maxTextBytes:
		apiErr = &apiError{http.StatusBadRequest, "text_too_large",
			fmt.Sprintf("prompt is %d bytes; the limit is %d", len(prompt), maxTextBytes)}
	case maxTokens < 1 || maxTokens > generateMaxTokens:
		apiErr = &apiError{http.StatusBadRequest, "invalid_input",
			fmt.Sprintf("max_tokens must be 1 to %d, got %d", generateMaxTokens, maxTokens)}
	case request.Model != "" && request.Model != generateModel:
		apiErr = &apiError{http.StatusBadRequest, "unknown_model",
			fmt.Sprintf("model %q is not served; available: %s", request.Model, generateModel)}
	case request.DeadlineMS != nil:
		d, err := resolveDeadline(laneBulk, request.DeadlineMS) // same 1 ms .. MAX_DEADLINE_MS range
		apiErr, budget = err, d
	}
	if apiErr != nil {
		writeAPIError(w, *apiErr)
		return
	}

	if apiErr := chargeTenant(w, r, laneGenerate, 1); apiErr != nil {
		writeAPIError(w, *apiErr)
		return
	}

	if !tryAcquireAdmission(laneGenerate, 1) {
		writeAPIError(w, *rejectCapacity(laneGenerate))
		return
	}
	defer releaseAdmission(laneGenerate, 1)

	ctx, cancel := context.WithTimeout(r.Context(), budget)
	defer cancel()
	streamGeneration(ctx, w, prompt, maxTokens)
}

func streamGeneration(ctx context.Context, w http.ResponseWriter, prompt string, maxTokens int) {
	body, _ := json.Marshal(map[string]any{
		"messages":   []map[string]string{{"role": "user", "content": prompt}},
		"max_tokens": maxTokens,
		"stream":     true,
	})
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, llmURL()+"/v1/chat/completions", bytes.NewReader(body))
	if err != nil {
		writeAPIError(w, apiError{http.StatusInternalServerError, "internal", "failed to create LLM request"})
		return
	}
	req.Header.Set("Content-Type", "application/json")

	start := time.Now()
	resp, err := llmClient.Do(req)
	if err != nil {
		if errors.Is(err, context.DeadlineExceeded) {
			writeAPIError(w, *deadlineError(laneGenerate, "waiting_for_worker"))
			return
		}
		writeAPIError(w, apiError{http.StatusBadGateway, "worker_unavailable", fmt.Sprintf("LLM unavailable: %v", err)})
		return
	}
	defer func() { _ = resp.Body.Close() }()
	if resp.StatusCode != http.StatusOK {
		writeAPIError(w, apiError{http.StatusBadGateway, "worker_error", fmt.Sprintf("LLM returned status %d", resp.StatusCode)})
		return
	}

	w.Header().Set("Content-Type", "text/event-stream")
	w.Header().Set("Cache-Control", "no-cache")
	w.WriteHeader(http.StatusOK)
	flusher, _ := w.(http.Flusher)

	send := func(event string, payload any) {
		data, _ := json.Marshal(payload)
		if event != "" {
			_, _ = fmt.Fprintf(w, "event: %s\n", event)
		}
		_, _ = fmt.Fprintf(w, "data: %s\n\n", data)
		if flusher != nil {
			flusher.Flush()
		}
	}

	tokens := 0
	var firstToken time.Duration
	tokensPerSecond := 0.0
	scanner := bufio.NewScanner(resp.Body)
	scanner.Buffer(make([]byte, 64*1024), 1024*1024)
	for scanner.Scan() {
		line := strings.TrimSpace(scanner.Text())
		if !strings.HasPrefix(line, "data: ") || line == "data: [DONE]" {
			continue
		}
		var chunk struct {
			Choices []struct {
				Delta struct {
					Content string `json:"content"`
				} `json:"delta"`
			} `json:"choices"`
			Timings struct {
				PredictedN         int     `json:"predicted_n"`
				PredictedPerSecond float64 `json:"predicted_per_second"`
			} `json:"timings"`
		}
		if json.Unmarshal([]byte(line[len("data: "):]), &chunk) != nil {
			continue
		}
		if chunk.Timings.PredictedN > 0 {
			tokens = chunk.Timings.PredictedN
			tokensPerSecond = chunk.Timings.PredictedPerSecond
		}
		if len(chunk.Choices) == 0 || chunk.Choices[0].Delta.Content == "" {
			continue
		}
		if firstToken == 0 {
			firstToken = time.Since(start)
			generateFirstToken.Observe(firstToken.Seconds())
		}
		generateTokensTotal.Inc()
		send("", map[string]string{"text": chunk.Choices[0].Delta.Content})
	}

	if err := scanner.Err(); err != nil || ctx.Err() != nil {
		code, message := "worker_error", "the LLM stream broke off"
		if errors.Is(ctx.Err(), context.DeadlineExceeded) {
			deadlineDroppedTotal.WithLabelValues(laneGenerate, "waiting_for_worker").Inc()
			code, message = "deadline_exceeded", "the request's deadline passed during generation"
		}
		send("error", ErrorResponse{Error: errorDetail{Code: code, Message: message}})
		return
	}
	send("", map[string]any{
		"done":           true,
		"tokens":         tokens,
		"first_token_ms": float64(firstToken.Microseconds()) / 1000,
		"tokens_per_s":   tokensPerSecond,
	})
}

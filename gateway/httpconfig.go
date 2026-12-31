package main

import (
	"encoding/json"
	"errors"
	"net/http"
	"os"
	"strconv"
	"time"
)

// Defaults; each can be overridden by an environment variable set in the
// ConfigMap (charts/inferedge/values.yaml, `config`) or docker-compose.yml.
const (
	defaultMaxBodyBytes       = 1 << 20 // 1 MiB, design doc section 7.1
	defaultWorkerMaxIdleConns = 256
)

var (
	maxBodyBytes int64 = defaultMaxBodyBytes

	// workerClient is shared by all requests so TCP connections to the
	// worker are reused. v1 built a new client per request.
	workerClient *http.Client

	// workerTransport is the pool under workerClient (which wraps it to add
	// trace headers).
	workerTransport *http.Transport
)

// envInt returns the positive integer in the named variable, or fallback.
func envInt(name string, fallback int) int {
	if value := os.Getenv(name); value != "" {
		if parsed, err := strconv.Atoi(value); err == nil && parsed > 0 {
			return parsed
		}
	}
	return fallback
}

func initHTTP() {
	maxBodyBytes = int64(envInt("MAX_BODY_BYTES", defaultMaxBodyBytes))
	maxTexts = envInt("MAX_TEXTS", defaultMaxTexts)
	maxTextBytes = envInt("MAX_TEXT_BYTES", defaultMaxTextBytes)
	if name := os.Getenv("DEFAULT_MODEL"); name != "" {
		defaultModel = name
	}

	idle := envInt("WORKER_MAX_IDLE_CONNS", defaultWorkerMaxIdleConns)
	transport := http.DefaultTransport.(*http.Transport).Clone()
	// The default keeps only 2 idle connections per host, so under load
	// most requests would still open a new connection to the one worker.
	transport.MaxIdleConns = idle
	transport.MaxIdleConnsPerHost = idle

	initDeadlines()
	initRerank()
	initGenerate()
	if err := initGRPC(); err != nil {
		panic(err)
	}

	// Each request's deadline bounds its worker call (context). This
	// timeout is only a backstop a little above the longest deadline.
	workerClient = &http.Client{
		Timeout:   maxDeadline + time.Second,
		Transport: tracedTransport(transport),
	}
	workerTransport = transport
}

// errBodyTooLarge is returned by decodeJSONBody when the body exceeds maxBodyBytes.
var errBodyTooLarge = errors.New("request body too large")

// decodeJSONBody reads at most maxBodyBytes from the request body into dst.
func decodeJSONBody(w http.ResponseWriter, r *http.Request, dst any) error {
	r.Body = http.MaxBytesReader(w, r.Body, maxBodyBytes)

	err := json.NewDecoder(r.Body).Decode(dst)

	var tooLarge *http.MaxBytesError
	if errors.As(err, &tooLarge) {
		return errBodyTooLarge
	}
	return err
}

// writeDecodeError maps a decodeJSONBody error to a 400 response.
func writeDecodeError(w http.ResponseWriter, err error) {
	if errors.Is(err, errBodyTooLarge) {
		writeAPIError(w, apiError{http.StatusBadRequest, "body_too_large", "request body too large"})
		return
	}
	writeAPIError(w, apiError{http.StatusBadRequest, "invalid_json", "invalid JSON body"})
}

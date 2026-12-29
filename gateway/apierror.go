package main

// Error responses (design.md section 7.1). Every error body has the shape
// {"error": {"code": "...", "message": "..."}}, on every endpoint.

import (
	"net/http"
	"strconv"
)

type errorDetail struct {
	Code    string `json:"code"`
	Message string `json:"message"`
}

type ErrorResponse struct {
	Error errorDetail `json:"error"`
}

// apiError is an error the handler turns into a response.
type apiError struct {
	Status  int
	Code    string
	Message string
}

// Seconds a client should wait before retrying a 503.
const retryAfterSeconds = 1

// codeForStatus gives the default code for errors that don't set their own.
var codeForStatus = map[int]string{
	http.StatusBadRequest:          "invalid_input",
	http.StatusNotFound:            "not_found",
	http.StatusMethodNotAllowed:    "method_not_allowed",
	http.StatusInternalServerError: "internal",
	http.StatusBadGateway:          "worker_error",
	http.StatusServiceUnavailable:  "unavailable",
}

func writeAPIError(w http.ResponseWriter, e apiError) {
	if o, ok := w.(*observedWriter); ok {
		o.code = e.Code // for the SLI metrics (slo.go)
	}
	if e.Status == http.StatusServiceUnavailable {
		w.Header().Set("Retry-After", strconv.Itoa(retryAfterSeconds))
	}
	if e.Status == http.StatusMethodNotAllowed {
		w.Header().Set("Allow", http.MethodPost)
	}
	writeJSON(w, e.Status, ErrorResponse{Error: errorDetail{Code: e.Code, Message: e.Message}})
}

// writeJSONError writes an error with the default code for its status.
func writeJSONError(w http.ResponseWriter, status int, message string) {
	code, ok := codeForStatus[status]
	if !ok {
		code = "error"
	}
	writeAPIError(w, apiError{Status: status, Code: code, Message: message})
}

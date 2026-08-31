package main

import (
	"encoding/json"
	"net/http"
	"os"
	"strconv"
)

type ErrorResponse struct {
	Error string `json:"error"`
}

var admissionSlots chan struct{}

func initAdmission() {
	size := 500

	if value := os.Getenv("ADMISSION_QUEUE_SIZE"); value != "" {
		if parsed, err := strconv.Atoi(value); err == nil && parsed > 0 {
			size = parsed
		}
	}

	admissionSlots = make(chan struct{}, size)
}

func tryAcquireAdmission() bool {
	select {
	case admissionSlots <- struct{}{}:
		return true
	default:
		return false
	}
}

func releaseAdmission() {
	<-admissionSlots
}

func writeJSON(w http.ResponseWriter, status int, data any) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(status)

	_ = json.NewEncoder(w).Encode(data)
}

func writeJSONError(w http.ResponseWriter, status int, message string) {
	writeJSON(
		w,
		status,
		ErrorResponse{
			Error: message,
		},
	)
}

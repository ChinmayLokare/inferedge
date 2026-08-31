package main

import (
	"crypto/rand"
	"encoding/hex"
	"encoding/json"
	"net/http"
	"strings"
	"time"
)

type JobRequest struct {
	Text string `json:"text"`
}

type JobCreateResponse struct {
	JobID  string `json:"job_id"`
	Status string `json:"status"`
}

type JobStatusResponse struct {
	JobID  string      `json:"job_id"`
	Status string      `json:"status"`
	Result interface{} `json:"result,omitempty"`
	Error  string      `json:"error,omitempty"`
}

type QueueJob struct {
	JobID string `json:"job_id"`
	Text  string `json:"text"`
}

func newRequestID() string {
	bytes := make([]byte, 8)

	if _, err := rand.Read(bytes); err != nil {
		return "unknown"
	}

	return hex.EncodeToString(bytes)
}

func createJobHandler(
	w http.ResponseWriter,
	r *http.Request,
) {
	if r.Method != http.MethodPost {
		writeJSONError(
			w,
			http.StatusMethodNotAllowed,
			"method not allowed",
		)
		return
	}

	var request JobRequest

	if err := json.NewDecoder(
		r.Body,
	).Decode(&request); err != nil {
		writeJSONError(
			w,
			http.StatusBadRequest,
			"invalid JSON body",
		)
		return
	}

	request.Text = strings.TrimSpace(
		request.Text,
	)

	if request.Text == "" {
		writeJSONError(
			w,
			http.StatusBadRequest,
			"text is required",
		)
		return
	}

	jobID := newRequestID()

	job := QueueJob{
		JobID: jobID,
		Text:  request.Text,
	}

	payload, err := json.Marshal(job)

	if err != nil {
		writeJSONError(
			w,
			http.StatusInternalServerError,
			"failed to encode job",
		)
		return
	}

	ctx := r.Context()

	jobKey := "job:" + jobID

	err = redisClient.HSet(
		ctx,
		jobKey,
		map[string]interface{}{
			"status": "queued",
			"created_at": time.Now().
				UTC().
				Format(time.RFC3339),
		},
	).Err()

	if err != nil {
		writeJSONError(
			w,
			http.StatusServiceUnavailable,
			"job queue unavailable",
		)
		return
	}

	err = redisClient.Expire(
		ctx,
		jobKey,
		time.Hour,
	).Err()

	if err != nil {
		writeJSONError(
			w,
			http.StatusServiceUnavailable,
			"failed to set job expiration",
		)
		return
	}

	err = redisClient.RPush(
		ctx,
		"jobs:queue",
		string(payload),
	).Err()

	if err != nil {
		writeJSONError(
			w,
			http.StatusServiceUnavailable,
			"failed to enqueue job",
		)
		return
	}

	asyncJobsQueuedTotal.Inc()

	writeJSON(
		w,
		http.StatusAccepted,
		JobCreateResponse{
			JobID:  jobID,
			Status: "queued",
		},
	)
}

func getJobHandler(
	w http.ResponseWriter,
	r *http.Request,
) {
	if r.Method != http.MethodGet {
		writeJSONError(
			w,
			http.StatusMethodNotAllowed,
			"method not allowed",
		)
		return
	}

	jobID := strings.TrimPrefix(
		r.URL.Path,
		"/v1/jobs/",
	)

	if jobID == "" {
		writeJSONError(
			w,
			http.StatusBadRequest,
			"job id is required",
		)
		return
	}

	ctx := r.Context()

	values, err := redisClient.HGetAll(
		ctx,
		"job:"+jobID,
	).Result()

	if err != nil {
		writeJSONError(
			w,
			http.StatusServiceUnavailable,
			"job store unavailable",
		)
		return
	}

	if len(values) == 0 {
		writeJSONError(
			w,
			http.StatusNotFound,
			"job not found",
		)
		return
	}

	response := JobStatusResponse{
		JobID:  jobID,
		Status: values["status"],
	}

	if values["error"] != "" {
		response.Error = values["error"]
	}

	if resultJSON := values["result"]; resultJSON != "" {
		var result interface{}

		if err := json.Unmarshal(
			[]byte(resultJSON),
			&result,
		); err == nil {
			response.Result = result
		}
	}

	writeJSON(
		w,
		http.StatusOK,
		response,
	)
}

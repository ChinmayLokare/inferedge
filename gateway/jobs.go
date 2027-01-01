package main

// Async jobs on Redis Streams (design.md section 7.6). The gateway writes
// the payload, the job hash and the stream entry in one transaction; the
// worker (worker/jobs.py) reads the stream through a consumer group, runs
// the job in the bulk lane, writes the result and only then acknowledges.

import (
	"crypto/rand"
	"encoding/hex"
	"encoding/json"
	"net/http"
	"strings"
	"time"

	"github.com/redis/go-redis/v9"
)

const (
	jobTTL     = 24 * time.Hour
	jobPayload = "jobs:payload:"
)

// jobStream is a variable so integration tests can use a stream no running
// worker reads.
var jobStream = "jobs:stream"

// JobRequest takes texts, or the v1 single "text".
type JobRequest struct {
	Texts []string `json:"texts"`
	Text  string   `json:"text"`
	Model string   `json:"model"`
}

type JobCreateResponse struct {
	JobID  string `json:"job_id"`
	Status string `json:"status"`
}

type JobStatusResponse struct {
	JobID    string          `json:"job_id"`
	Status   string          `json:"status"`
	Attempts int             `json:"attempts"`
	Result   json.RawMessage `json:"result,omitempty"`
	Error    string          `json:"error,omitempty"`
}

func newRequestID() string {
	bytes := make([]byte, 8)

	if _, err := rand.Read(bytes); err != nil {
		return "unknown"
	}

	return hex.EncodeToString(bytes)
}

func jobKey(id string) string { return "job:" + id }

func createJobHandler(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodPost {
		writeJSONError(w, http.StatusMethodNotAllowed, "method not allowed")
		return
	}

	var request JobRequest
	if err := decodeJSONBody(w, r, &request); err != nil {
		writeDecodeError(w, err)
		return
	}

	texts := request.Texts
	if len(texts) == 0 && request.Text != "" {
		texts = []string{request.Text} // v1 shape
	}
	model, apiErr := resolveModel(request.Model)
	if apiErr == nil {
		apiErr = validateTexts(texts)
	}
	if apiErr != nil {
		writeAPIError(w, *apiErr)
		return
	}

	if apiErr := chargeTenant(w, r, laneBulk, len(texts)); apiErr != nil {
		writeAPIError(w, *apiErr)
		return
	}

	payload, err := json.Marshal(texts)
	if err != nil {
		writeJSONError(w, http.StatusInternalServerError, "failed to encode job")
		return
	}

	jobID := newRequestID()
	payloadKey := jobPayload + jobID
	now := time.Now().UTC().Format(time.RFC3339)

	// One transaction: a job is either fully queued or not at all.
	_, err = redisClient.TxPipelined(r.Context(), func(pipe redis.Pipeliner) error {
		pipe.Set(r.Context(), payloadKey, payload, jobTTL)
		pipe.HSet(r.Context(), jobKey(jobID), map[string]any{
			"status":     "queued",
			"attempts":   0,
			"model":      model,
			"texts":      len(texts),
			"created_at": now,
			"updated_at": now,
		})
		pipe.Expire(r.Context(), jobKey(jobID), jobTTL)
		pipe.XAdd(r.Context(), &redis.XAddArgs{
			Stream: jobStream,
			Values: map[string]any{"job_id": jobID, "model": model, "payload_key": payloadKey},
		})
		return nil
	})
	if err != nil {
		writeAPIError(w, apiError{http.StatusServiceUnavailable, "unavailable", "job queue unavailable"})
		return
	}

	asyncJobsQueuedTotal.Inc()
	writeJSON(w, http.StatusAccepted, JobCreateResponse{JobID: jobID, Status: "queued"})
}

func getJobHandler(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodGet {
		writeAPIError(w, apiError{http.StatusMethodNotAllowed, "method_not_allowed", "method not allowed"})
		return
	}

	jobID := strings.TrimPrefix(r.URL.Path, "/v1/jobs/")
	if jobID == "" {
		writeJSONError(w, http.StatusBadRequest, "job id is required")
		return
	}

	values, err := redisClient.HGetAll(r.Context(), jobKey(jobID)).Result()
	if err != nil {
		writeAPIError(w, apiError{http.StatusServiceUnavailable, "unavailable", "job store unavailable"})
		return
	}
	if len(values) == 0 {
		writeJSONError(w, http.StatusNotFound, "job not found")
		return
	}

	response := JobStatusResponse{JobID: jobID, Status: values["status"], Error: values["error"]}
	response.Attempts = atoiOrZero(values["attempts"])
	if result := values["result"]; result != "" {
		response.Result = withV1Embedding(result)
	}

	writeJSON(w, http.StatusOK, response)
}

// withV1Embedding adds the v1 "embedding" field to a one-text result, so
// v1 clients that read result.embedding keep working.
func withV1Embedding(result string) json.RawMessage {
	var parsed map[string]any
	if err := json.Unmarshal([]byte(result), &parsed); err != nil {
		return json.RawMessage(result)
	}
	if embeddings, ok := parsed["embeddings"].([]any); ok && len(embeddings) == 1 {
		parsed["embedding"] = embeddings[0]
	}
	out, err := json.Marshal(parsed)
	if err != nil {
		return json.RawMessage(result)
	}
	return out
}

func atoiOrZero(s string) int {
	n := 0
	for _, c := range s {
		if c < '0' || c > '9' {
			return 0
		}
		n = n*10 + int(c-'0')
	}
	return n
}

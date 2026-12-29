package main

// Integration tests against a real Redis. They skip when Redis is not
// reachable at REDIS_URL (default redis://localhost:6379), so `go test`
// works without Docker. CI runs them with a Redis service container.

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"

	"github.com/redis/go-redis/v9"
)

func requireRedis(t *testing.T) {
	t.Helper()
	initRedis()

	ctx, cancel := context.WithTimeout(context.Background(), time.Second)
	defer cancel()

	if err := redisClient.Ping(ctx).Err(); err != nil {
		t.Skipf("Redis not reachable, skipping integration test: %v", err)
	}
}

// postInference sends one request through the handler and decodes the reply.
func postInference(t *testing.T, text string) InferenceResponse {
	t.Helper()
	body, _ := json.Marshal(InferenceRequest{Text: text})
	req := httptest.NewRequest(http.MethodPost, "/v1/inference", strings.NewReader(string(body)))
	rec := httptest.NewRecorder()
	inferenceHandler(rec, req)

	if rec.Code != http.StatusOK {
		t.Fatalf("status = %d, want 200 (body %s)", rec.Code, rec.Body.String())
	}
	var resp InferenceResponse
	if err := json.Unmarshal(rec.Body.Bytes(), &resp); err != nil {
		t.Fatalf("bad response: %v", err)
	}
	return resp
}

func TestCacheMissThenHitRedis(t *testing.T) {
	requireRedis(t)
	ctx := context.Background()
	worker, calls := fakeWorker(t, 200, oneEmbedding)
	t.Setenv("WORKER_URL", worker.URL)
	t.Setenv("CACHE_ENABLED", "true")
	t.Setenv("ADMISSION_LIMIT", "10")
	initAdmission()
	initHTTP()
	currentModel.Store(nil)
	t.Cleanup(func() { currentModel.Store(nil) })

	text := "Pump pressure dropped below threshold " + newRequestID()
	key, _ := cacheKey(testModel, text)
	t.Cleanup(func() { redisClient.Del(ctx, key) })

	miss := postInference(t, text)
	if miss.CacheHit || *calls != 1 {
		t.Fatalf("first call: hit=%v worker calls=%d, want miss and 1 call", miss.CacheHit, *calls)
	}

	// The value is float32 bytes under the model's own key.
	raw, err := redisClient.Get(ctx, key).Bytes()
	if err != nil || len(raw) != 3*4 {
		t.Fatalf("stored value: %d bytes, err %v; want 12 bytes at %s", len(raw), err, key)
	}
	if ttl := redisClient.TTL(ctx, key).Val(); ttl <= 0 || ttl > time.Hour {
		t.Errorf("TTL = %v, want (0, 1h]", ttl)
	}

	// Normalization: a differently cased and spaced copy hits.
	hit := postInference(t, "  "+strings.ToUpper(text)+"  ")
	if !hit.CacheHit || *calls != 1 {
		t.Fatalf("second call: hit=%v worker calls=%d, want hit and still 1 call", hit.CacheHit, *calls)
	}
	if hit.InferenceMS != 0 {
		t.Errorf("hit inference_ms = %v, want 0 (no inference ran)", hit.InferenceMS)
	}
	for i := range miss.Embedding {
		if hit.Embedding[i] != miss.Embedding[i] {
			t.Errorf("value %d: hit %v != miss %v", i, hit.Embedding[i], miss.Embedding[i])
		}
	}
}

func TestCacheIgnoresOtherModelVersionRedis(t *testing.T) {
	requireRedis(t)
	ctx := context.Background()

	text := "pump pressure " + newRequestID()
	oldKey, _ := cacheKey(testModel, text)
	t.Cleanup(func() { redisClient.Del(ctx, oldKey) })
	if err := setCachedEmbedding(ctx, oldKey, []float64{1, 2, 3}); err != nil {
		t.Fatalf("seed: %v", err)
	}

	// Workers now report v2: the v1 entry must not be served.
	v2 := testModel
	v2.Version = "v2"

	if _, hit := lookupCache(ctx, &v2, text); hit {
		t.Error("lookup under v2 returned the v1 entry")
	}

	if got, hit := lookupCache(ctx, &testModel, text); !hit || len(got) != 3 || got[2] != 3 {
		t.Errorf("lookup under v1: hit=%v got=%v, want the seeded entry", hit, got)
	}
}

func TestJobCreateAndGetRedis(t *testing.T) {
	requireRedis(t)
	ctx := context.Background()
	t.Setenv("DEFAULT_MODEL", "test-model")
	initHTTP()
	// A private stream: a worker running against this Redis must not take the job.
	oldStream := jobStream
	jobStream = "jobs:stream:test:" + newRequestID()
	t.Cleanup(func() { redisClient.Del(ctx, jobStream); jobStream = oldStream })

	req := httptest.NewRequest(http.MethodPost, "/v1/jobs", strings.NewReader(`{"text":"pump pressure"}`))
	rec := httptest.NewRecorder()
	createJobHandler(rec, req)

	if rec.Code != http.StatusAccepted {
		t.Fatalf("create status = %d, want 202 (body %s)", rec.Code, rec.Body.String())
	}

	var created JobCreateResponse
	if err := json.Unmarshal(rec.Body.Bytes(), &created); err != nil || created.JobID == "" {
		t.Fatalf("bad create response %s: %v", rec.Body.String(), err)
	}
	id := created.JobID

	// Find our stream entry, and remove everything so no running worker picks it up.
	entries, _ := redisClient.XRange(ctx, jobStream, "-", "+").Result()
	var entry *redis.XMessage
	for i := range entries {
		if entries[i].Values["job_id"] == id {
			entry = &entries[i]
		}
	}
	t.Cleanup(func() {
		redisClient.Del(ctx, jobKey(id), jobPayload+id)
		if entry != nil {
			redisClient.XDel(ctx, jobStream, entry.ID)
		}
	})

	if entry == nil || entry.Values["payload_key"] != jobPayload+id || entry.Values["model"] != "test-model" {
		t.Fatalf("stream entry = %+v, want job_id, model and payload_key", entry)
	}
	if payload := redisClient.Get(ctx, jobPayload+id).Val(); payload != `["pump pressure"]` {
		t.Errorf("payload = %q, want the texts as JSON", payload)
	}
	if ttl := redisClient.TTL(ctx, jobKey(id)).Val(); ttl <= 23*time.Hour {
		t.Errorf("job TTL = %v, want about 24 h", ttl)
	}

	status := getJob(t, id)
	if status.Status != "queued" || status.Attempts != 0 || status.Result != nil {
		t.Errorf("new job = %+v, want queued, 0 attempts, no result", status)
	}

	// What the worker writes when it finishes.
	redisClient.HSet(ctx, jobKey(id), "status", "completed", "attempts", 1, "result", `{"embeddings":[[0.5,-0.25]]}`)
	status = getJob(t, id)
	var result struct {
		Embeddings [][]float64 `json:"embeddings"`
		Embedding  []float64   `json:"embedding"`
	}
	if err := json.Unmarshal(status.Result, &result); err != nil {
		t.Fatalf("result %s: %v", status.Result, err)
	}
	if status.Status != "completed" || status.Attempts != 1 || len(result.Embeddings) != 1 || result.Embedding[1] != -0.25 {
		t.Errorf("completed job = %+v / %+v, want embeddings and the v1 embedding", status, result)
	}

	missing := httptest.NewRequest(http.MethodGet, "/v1/jobs/does-not-exist", nil)
	rec = httptest.NewRecorder()
	getJobHandler(rec, missing)
	if rec.Code != http.StatusNotFound {
		t.Errorf("unknown job: code=%d, want 404", rec.Code)
	}
}

func getJob(t *testing.T, id string) JobStatusResponse {
	t.Helper()
	rec := httptest.NewRecorder()
	getJobHandler(rec, httptest.NewRequest(http.MethodGet, "/v1/jobs/"+id, nil))
	var status JobStatusResponse
	if err := json.Unmarshal(rec.Body.Bytes(), &status); err != nil || rec.Code != http.StatusOK {
		t.Fatalf("get job: %d %s", rec.Code, rec.Body.String())
	}
	return status
}

func TestEmbedMixedHitsAndMissesRedis(t *testing.T) {
	requireRedis(t)
	ctx := context.Background()
	ew := newEchoWorker(t)
	setupGateway(t, ew.server.URL, true)
	currentModel.Store(nil)
	t.Cleanup(func() { currentModel.Store(nil) })

	id := newRequestID()
	a, b, c := "pump pressure "+id, "fan failure "+id, "belt vibration "+id
	for _, text := range []string{a, b, c} {
		key, _ := cacheKey(testModel, text)
		t.Cleanup(func() { redisClient.Del(ctx, key) })
	}

	if rec := postJSON(embedHandler, "/v1/embed", `{"texts":["`+a+`","`+b+`"]}`); rec.Code != http.StatusOK {
		t.Fatalf("first call: %d %s", rec.Code, rec.Body.String())
	}

	// The miss is second, so a mix-up between its place in the request and
	// its place in the worker call shows.
	rec := postJSON(embedHandler, "/v1/embed", `{"texts":["`+strings.ToUpper(a)+`","`+c+`"]}`)
	var resp EmbedResponse
	if err := json.Unmarshal(rec.Body.Bytes(), &resp); err != nil || rec.Code != http.StatusOK {
		t.Fatalf("second call: %d %s", rec.Code, rec.Body.String())
	}

	if !resp.CacheHits[0] || resp.CacheHits[1] {
		t.Errorf("cache_hits = %v, want [true false]", resp.CacheHits)
	}
	// Only the miss goes to the worker; the hit keeps its place in the answer.
	if last := ew.requests[len(ew.requests)-1]; len(last) != 1 || last[0] != c {
		t.Errorf("worker got %q, want only %q", last, c)
	}
	if len(resp.Embeddings[1]) == 0 || resp.Embeddings[0][0] != float64(len(a)) || resp.Embeddings[1][0] != float64(len(c)) {
		t.Errorf("embeddings out of order: %v", resp.Embeddings)
	}

	// All hits: no worker call, timing zero, model still reported.
	calls := len(ew.requests)
	rec = postJSON(embedHandler, "/v1/embed", `{"texts":["`+b+`","`+a+`"]}`)
	resp = EmbedResponse{}
	_ = json.Unmarshal(rec.Body.Bytes(), &resp)
	if len(ew.requests) != calls || resp.Timing != (Timing{}) || resp.Model != (ModelRef{"test-model", "v1"}) {
		t.Errorf("all-hit call: worker calls %d->%d, timing %+v, model %+v", calls, len(ew.requests), resp.Timing, resp.Model)
	}
}

func TestCacheHitsBypassFullAdmissionRedis(t *testing.T) {
	requireRedis(t)
	ctx := context.Background()
	ew := newEchoWorker(t)
	setupGateway(t, ew.server.URL, true)
	t.Setenv("ADMISSION_LIMIT", "1")
	initAdmission()
	currentModel.Store(nil)
	t.Cleanup(func() { currentModel.Store(nil) })

	text := "pump pressure " + newRequestID()
	key, _ := cacheKey(testModel, text)
	t.Cleanup(func() { redisClient.Del(ctx, key) })
	if rec := postJSON(embedHandler, "/v1/embed", `{"texts":["`+text+`"]}`); rec.Code != http.StatusOK {
		t.Fatalf("warm-up call: %d %s", rec.Code, rec.Body.String())
	}

	if !tryAcquireAdmission(laneInteractive, 1) { // admission is now full
		t.Fatal("could not fill admission")
	}
	defer releaseAdmission(laneInteractive, 1)

	hit := postJSON(embedHandler, "/v1/embed", `{"texts":["`+text+`"]}`)
	if hit.Code != http.StatusOK {
		t.Errorf("all-hit request while full: %d %s, want 200", hit.Code, hit.Body.String())
	}
	miss := postJSON(embedHandler, "/v1/embed", `{"texts":["something new `+newRequestID()+`"]}`)
	if miss.Code != http.StatusServiceUnavailable || decodeError(t, miss).Code != "overloaded" {
		t.Errorf("miss while full: %d %s, want 503 overloaded", miss.Code, miss.Body.String())
	}
}

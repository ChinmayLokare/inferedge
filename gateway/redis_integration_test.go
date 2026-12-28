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

func TestCacheRoundTripRedis(t *testing.T) {
	requireRedis(t)
	ctx := context.Background()
	text := "integration test " + newRequestID()
	t.Cleanup(func() { redisClient.Del(ctx, cacheKey(text)) })

	if _, hit, err := getCachedInference(ctx, text); err != nil || hit {
		t.Fatalf("before set: hit=%v err=%v, want miss", hit, err)
	}

	want := CachedInference{Embedding: []float64{0.25, -0.5}, InferenceMS: 4.2}
	if err := setCachedInference(ctx, text, want); err != nil {
		t.Fatalf("set: %v", err)
	}

	// Normalization means a differently spaced and cased copy hits too.
	got, hit, err := getCachedInference(ctx, "  "+strings.ToUpper(text)+"  ")
	if err != nil || !hit {
		t.Fatalf("after set: hit=%v err=%v, want hit", hit, err)
	}
	if len(got.Embedding) != 2 || got.Embedding[1] != -0.5 || got.InferenceMS != 4.2 {
		t.Errorf("got %+v, want %+v", got, want)
	}

	ttl := redisClient.TTL(ctx, cacheKey(text)).Val()
	if ttl <= 0 || ttl > time.Hour {
		t.Errorf("TTL = %v, want (0, 1h]", ttl)
	}
}

func TestJobCreateAndGetRedis(t *testing.T) {
	requireRedis(t)
	ctx := context.Background()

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
	t.Cleanup(func() {
		redisClient.Del(ctx, "job:"+created.JobID)
		// Remove our queue entry so a running worker does not pick it up.
		redisClient.LRem(ctx, "jobs:queue", 0, `{"job_id":"`+created.JobID+`","text":"pump pressure"}`)
	})

	get := httptest.NewRequest(http.MethodGet, "/v1/jobs/"+created.JobID, nil)
	rec = httptest.NewRecorder()
	getJobHandler(rec, get)

	var status JobStatusResponse
	if err := json.Unmarshal(rec.Body.Bytes(), &status); err != nil {
		t.Fatalf("bad status response: %v", err)
	}
	if rec.Code != http.StatusOK || status.Status != "queued" {
		t.Errorf("get: code=%d status=%q, want 200 queued", rec.Code, status.Status)
	}

	missing := httptest.NewRequest(http.MethodGet, "/v1/jobs/does-not-exist", nil)
	rec = httptest.NewRecorder()
	getJobHandler(rec, missing)
	if rec.Code != http.StatusNotFound {
		t.Errorf("unknown job: code=%d, want 404", rec.Code)
	}
}

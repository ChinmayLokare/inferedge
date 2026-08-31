package main

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"os"
	"strings"
	"time"

	"github.com/redis/go-redis/v9"
)

var redisClient *redis.Client

type CachedInference struct {
	Embedding   []float64 `json:"embedding"`
	InferenceMS float64   `json:"inference_ms"`
}

func initRedis() {
	redisURL := os.Getenv("REDIS_URL")
	if redisURL == "" {
		redisURL = "redis://localhost:6379"
	}

	options, err := redis.ParseURL(redisURL)
	if err != nil {
		panic(err)
	}

	redisClient = redis.NewClient(options)
}

func normalizeText(text string) string {
	fields := strings.Fields(strings.ToLower(strings.TrimSpace(text)))
	return strings.Join(fields, " ")
}

func cacheKey(text string) string {
	normalized := normalizeText(text)

	hash := sha256.Sum256([]byte(normalized))

	return "cache:" + hex.EncodeToString(hash[:])
}

func getCachedInference(
	ctx context.Context,
	text string,
) (*CachedInference, bool, error) {
	key := cacheKey(text)

	value, err := redisClient.Get(ctx, key).Result()

	if err == redis.Nil {
		return nil, false, nil
	}

	if err != nil {
		return nil, false, err
	}

	var cached CachedInference

	if err := json.Unmarshal([]byte(value), &cached); err != nil {
		return nil, false, err
	}

	return &cached, true, nil
}

func setCachedInference(
	ctx context.Context,
	text string,
	result CachedInference,
) error {
	key := cacheKey(text)

	value, err := json.Marshal(result)
	if err != nil {
		return err
	}

	return redisClient.Set(
		ctx,
		key,
		value,
		1*time.Hour,
	).Err()
}

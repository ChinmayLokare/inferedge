package main

// Embedding cache (design.md section 7.5).
//
//	key    cache:{model}:{version}:{sha256(normalize(model, text))}
//	value  float32 little-endian bytes (384 x 4 = 1,536 bytes for MiniLM)
//	ttl    CACHE_TTL_SECONDS (default 3600)
//
// The gateway does not decide which model version is live. It learns the
// name, version and normalization rule from the worker's responses, so a
// rollout can never serve embeddings cached for another version. Until the
// first worker response after startup, cache reads are skipped.

import (
	"context"
	"crypto/sha256"
	"encoding/binary"
	"encoding/hex"
	"errors"
	"math"
	"os"
	"strings"
	"sync/atomic"
	"time"

	"github.com/redis/go-redis/v9"
)

var redisClient *redis.Client

const defaultCacheTTLSeconds = 3600

var cacheTTL = defaultCacheTTLSeconds * time.Second

// modelInfo is what the worker reports about the model that served a request.
type modelInfo struct {
	Name          string
	Version       string
	Normalization string
}

// currentModel holds the last model info a worker reported; nil until then.
var currentModel atomic.Pointer[modelInfo]

// normalizers maps a registry normalization rule to its function.
// An unknown rule means the text can't be keyed safely, so it isn't cached.
var normalizers = map[string]func(string) string{
	"lowercase_collapse_whitespace": func(text string) string {
		return collapseWhitespace(strings.ToLower(text))
	},
	"collapse_whitespace": collapseWhitespace,
}

var errBadCachedValue = errors.New("cached embedding has invalid length")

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
	cacheTTL = time.Duration(envInt("CACHE_TTL_SECONDS", defaultCacheTTLSeconds)) * time.Second
}

func collapseWhitespace(text string) string {
	return strings.Join(strings.Fields(text), " ")
}

// validPart rejects empty parts and parts that would break the key layout.
func validPart(s string) bool {
	return s != "" && !strings.ContainsAny(s, ": \t\r\n")
}

// cacheKey returns the key for text under model m, and false when the text
// must not be cached (unknown normalization rule, or a bad name or version).
func cacheKey(m modelInfo, text string) (string, bool) {
	normalize, ok := normalizers[m.Normalization]
	if !ok || !validPart(m.Name) || !validPart(m.Version) {
		return "", false
	}

	hash := sha256.Sum256([]byte(normalize(text)))

	return "cache:" + m.Name + ":" + m.Version + ":" + hex.EncodeToString(hash[:]), true
}

// encodeEmbedding stores each value as a float32, little-endian.
func encodeEmbedding(embedding []float64) []byte {
	buf := make([]byte, 4*len(embedding))
	for i, v := range embedding {
		binary.LittleEndian.PutUint32(buf[4*i:], math.Float32bits(float32(v)))
	}
	return buf
}

func decodeEmbedding(buf []byte) ([]float64, error) {
	if len(buf) == 0 || len(buf)%4 != 0 {
		return nil, errBadCachedValue
	}

	embedding := make([]float64, len(buf)/4)
	for i := range embedding {
		embedding[i] = float64(math.Float32frombits(binary.LittleEndian.Uint32(buf[4*i:])))
	}
	return embedding, nil
}

func getCachedEmbedding(ctx context.Context, key string) ([]float64, bool, error) {
	value, err := redisClient.Get(ctx, key).Bytes()

	if err == redis.Nil {
		return nil, false, nil
	}

	if err != nil {
		return nil, false, err
	}

	embedding, err := decodeEmbedding(value)
	if err != nil {
		return nil, false, err
	}

	return embedding, true, nil
}

func setCachedEmbedding(ctx context.Context, key string, embedding []float64) error {
	return redisClient.Set(ctx, key, encodeEmbedding(embedding), cacheTTL).Err()
}

// lookupCache returns the cached embedding for text under model m, the
// model the workers last reported (nil if none yet). Redis errors and bad
// values count as misses.
func lookupCache(ctx context.Context, m *modelInfo, text string) ([]float64, bool) {
	if m == nil {
		cacheSkippedTotal.WithLabelValues("model_unknown").Inc()
		return nil, false
	}

	key, ok := cacheKey(*m, text)
	if !ok {
		cacheSkippedTotal.WithLabelValues("bad_model_info").Inc()
		return nil, false
	}

	embedding, hit, err := getCachedEmbedding(ctx, key)
	if err != nil {
		cacheErrorsTotal.WithLabelValues("get").Inc()
		return nil, false
	}
	return embedding, hit
}

// storeCache writes the embedding under the model that produced it.
func storeCache(ctx context.Context, m modelInfo, text string, embedding []float64) {
	key, ok := cacheKey(m, text)
	if !ok {
		cacheSkippedTotal.WithLabelValues("bad_model_info").Inc()
		return
	}

	if err := setCachedEmbedding(ctx, key, embedding); err != nil {
		cacheErrorsTotal.WithLabelValues("set").Inc()
	}
}

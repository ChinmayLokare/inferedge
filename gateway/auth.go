package main

// API keys and per-tenant rate limits (design.md 7.11, M3 step 2).
//
// Every /v1/* request carries "Authorization: Bearer <key>". The gateway
// holds only the SHA-256 of each key (API_KEYS_FILE, a YAML map of hash to
// tenant, mounted from a Kubernetes Secret or the git-ignored secrets/
// folder) and each tenant's token bucket (TENANTS_FILE). Handlers charge the
// tenant after validating a request: one token per text or passage, one per
// generate call, so a big batch costs what it asks of the worker.

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"fmt"
	"log"
	"math"
	"net/http"
	"os"
	"strconv"
	"strings"
	"time"

	"go.yaml.in/yaml/v3"
)

type tenantLimit struct {
	RatePerSecond float64 `yaml:"rate_per_second"`
	Burst         float64 `yaml:"burst"`
}

type authConfig struct {
	keys    map[[sha256.Size]byte]string // key hash -> tenant
	tenants map[string]tenantLimit
}

var (
	// auth is nil when AUTH_DISABLED=true, and in unit tests that call
	// handlers directly.
	auth    *authConfig
	limiter rateLimiter
)

type tenantKey struct{}

// tenantFrom returns the tenant the middleware authenticated, if any.
func tenantFrom(ctx context.Context) (string, bool) {
	t, ok := ctx.Value(tenantKey{}).(string)
	return t, ok
}

func hashAPIKey(key string) [sha256.Size]byte { return sha256.Sum256([]byte(key)) }

// parseAuthConfig checks both files together: every key's tenant must have
// limits, and every burst must fit one full request (maxTexts texts).
func parseAuthConfig(keysYAML, tenantsYAML []byte, maxTexts int) (*authConfig, error) {
	var tf struct {
		Tenants map[string]tenantLimit `yaml:"tenants"`
	}
	if err := yaml.Unmarshal(tenantsYAML, &tf); err != nil {
		return nil, fmt.Errorf("tenants: %w", err)
	}
	for name, l := range tf.Tenants {
		if l.RatePerSecond <= 0 {
			return nil, fmt.Errorf("tenants: %s: rate_per_second must be > 0", name)
		}
		if l.Burst < float64(maxTexts) {
			return nil, fmt.Errorf("tenants: %s: burst %.0f is below MAX_TEXTS %d, so a full request could never pass", name, l.Burst, maxTexts)
		}
	}
	var raw map[string]string
	if err := yaml.Unmarshal(keysYAML, &raw); err != nil {
		return nil, fmt.Errorf("api keys: %w", err)
	}
	cfg := &authConfig{keys: map[[sha256.Size]byte]string{}, tenants: tf.Tenants}
	for h, tenant := range raw {
		b, err := hex.DecodeString(strings.ToLower(h))
		if err != nil || len(b) != sha256.Size {
			return nil, fmt.Errorf("api keys: %q is not a hex SHA-256", h)
		}
		if _, ok := tf.Tenants[tenant]; !ok {
			return nil, fmt.Errorf("api keys: tenant %q has no limits in the tenants file", tenant)
		}
		cfg.keys[[sha256.Size]byte(b)] = tenant
	}
	if len(cfg.keys) == 0 {
		return nil, fmt.Errorf("api keys: no keys loaded")
	}
	return cfg, nil
}

// initAuth loads keys and tenants. It runs after initHTTP (maxTexts) and
// initRedis. A gateway that can't load its keys refuses to start: it never
// falls back to serving without authentication.
func initAuth() {
	if os.Getenv("AUTH_DISABLED") == "true" {
		log.Println("WARNING: AUTH_DISABLED=true, serving /v1/* without API keys or rate limits")
		return
	}
	keys, err := os.ReadFile(os.Getenv("API_KEYS_FILE"))
	if err != nil {
		log.Fatalf("API_KEYS_FILE: %v (run make api-keys, or set AUTH_DISABLED=true for local experiments)", err)
	}
	tenants, err := os.ReadFile(os.Getenv("TENANTS_FILE"))
	if err != nil {
		log.Fatalf("TENANTS_FILE: %v", err)
	}
	cfg, err := parseAuthConfig(keys, tenants, maxTexts)
	if err != nil {
		log.Fatal(err)
	}
	auth = cfg
	limiter = newRedisLimiter(redisClient)
	// Load the Lua script now: otherwise the first request pays for dialing
	// Redis and loading it, can pass the 50 ms timeout and fail open (seen
	// once per gateway start in the M3 step 2 benchmark).
	ctx, cancel := context.WithTimeout(context.Background(), 2*time.Second)
	defer cancel()
	if err := tokenBucketScript.Load(ctx, redisClient).Err(); err != nil {
		log.Printf("auth: could not preload the rate-limit script (will load on first use): %v", err)
	}
	log.Printf("auth: %d API keys for %d tenants", len(cfg.keys), len(cfg.tenants))
}

// requireAPIKey rejects requests without a known key and records the tenant.
func requireAPIKey(next http.HandlerFunc) http.HandlerFunc {
	return func(w http.ResponseWriter, r *http.Request) {
		if auth == nil {
			next(w, r)
			return
		}
		header := r.Header.Get("Authorization")
		key, ok := strings.CutPrefix(header, "Bearer ")
		if !ok || key == "" {
			authRejected.WithLabelValues("missing").Inc()
			unauthorized(w, "missing API key: send Authorization: Bearer <key>")
			return
		}
		tenant, known := auth.keys[hashAPIKey(key)]
		if !known {
			authRejected.WithLabelValues("invalid").Inc()
			unauthorized(w, "invalid API key")
			return
		}
		next(w, r.WithContext(context.WithValue(r.Context(), tenantKey{}, tenant)))
	}
}

func unauthorized(w http.ResponseWriter, message string) {
	w.Header().Set("WWW-Authenticate", `Bearer realm="inferedge"`)
	writeAPIError(w, apiError{http.StatusUnauthorized, "unauthorized", message})
}

// rateLimitTimeout bounds the Redis call, so a slow Redis can't stall requests.
const rateLimitTimeout = 50 * time.Millisecond

// chargeTenant takes cost tokens from the caller's bucket. It returns a 429
// error (and sets Retry-After) when the bucket is short. If Redis can't
// answer, the request passes: rate limits are for fairness, and the key
// check above, which never depends on Redis, still applies.
func chargeTenant(w http.ResponseWriter, r *http.Request, lane string, cost int) *apiError {
	if auth == nil || limiter == nil {
		return nil
	}
	tenant, ok := tenantFrom(r.Context())
	if !ok {
		return nil // handler called without the middleware (tests)
	}
	limit := auth.tenants[tenant]
	ctx, cancel := context.WithTimeout(r.Context(), rateLimitTimeout)
	defer cancel()
	allowed, wait, err := limiter.allow(ctx, tenant, limit, cost)
	if err != nil {
		rateLimitErrors.Inc()
		return nil
	}
	if allowed {
		return nil
	}
	admissionRejectedByReason.WithLabelValues(lane, "rate_limit").Inc()
	w.Header().Set("Retry-After", strconv.Itoa(int(math.Max(1, math.Ceil(wait.Seconds())))))
	return &apiError{http.StatusTooManyRequests, "rate_limited",
		fmt.Sprintf("tenant %s is over its limit of %.0f texts/s", tenant, limit.RatePerSecond)}
}

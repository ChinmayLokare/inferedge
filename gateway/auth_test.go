package main

import (
	"context"
	"encoding/hex"
	"encoding/json"
	"errors"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"

	"github.com/prometheus/client_golang/prometheus/testutil"
)

func testKeyHash(key string) string {
	h := hashAPIKey(key)
	return hex.EncodeToString(h[:])
}

const testTenants = `tenants:
  acme: {rate_per_second: 10, burst: 64}
  other: {rate_per_second: 5, burst: 64}
`

// withAuth installs a made-up key for tenant acme and a limiter, and
// restores the globals after the test.
func withAuth(t *testing.T, l rateLimiter) {
	t.Helper()
	cfg, err := parseAuthConfig([]byte(testKeyHash("key-acme-test")+": acme\n"), []byte(testTenants), 64)
	if err != nil {
		t.Fatal(err)
	}
	oldAuth, oldLimiter := auth, limiter
	auth, limiter = cfg, l
	t.Cleanup(func() { auth, limiter = oldAuth, oldLimiter })
}

func TestRequireAPIKey(t *testing.T) {
	withAuth(t, nil)
	tests := []struct {
		name       string
		header     string
		wantStatus int
		wantTenant string
	}{
		{"no header", "", 401, ""},
		{"wrong scheme", "Basic key-acme-test", 401, ""},
		{"empty bearer", "Bearer ", 401, ""},
		{"unknown key", "Bearer key-nobody", 401, ""},
		{"key with a space appended", "Bearer key-acme-test ", 401, ""},
		{"valid key", "Bearer key-acme-test", 200, "acme"},
	}
	for _, tc := range tests {
		t.Run(tc.name, func(t *testing.T) {
			gotTenant := ""
			h := requireAPIKey(func(w http.ResponseWriter, r *http.Request) {
				gotTenant, _ = tenantFrom(r.Context())
				w.WriteHeader(200)
			})
			req := httptest.NewRequest(http.MethodPost, "/v1/embed", nil)
			if tc.header != "" {
				req.Header.Set("Authorization", tc.header)
			}
			rec := httptest.NewRecorder()
			h(rec, req)
			if rec.Code != tc.wantStatus || gotTenant != tc.wantTenant {
				t.Fatalf("status %d tenant %q, want %d %q", rec.Code, gotTenant, tc.wantStatus, tc.wantTenant)
			}
			if tc.wantStatus == 401 {
				var body ErrorResponse
				_ = json.Unmarshal(rec.Body.Bytes(), &body)
				if body.Error.Code != "unauthorized" || rec.Header().Get("WWW-Authenticate") == "" {
					t.Errorf("401 body %s, WWW-Authenticate %q", rec.Body.String(), rec.Header().Get("WWW-Authenticate"))
				}
				if strings.Contains(rec.Body.String(), "key-acme-test") {
					t.Error("error body echoes a key")
				}
			}
		})
	}
}

func TestParseAuthConfigErrors(t *testing.T) {
	good := testKeyHash("k") + ": acme\n"
	tests := []struct{ name, keys, tenants string }{
		{"hash not hex", "zz: acme\n", testTenants},
		{"hash too short", "abcd: acme\n", testTenants},
		{"tenant without limits", testKeyHash("k") + ": ghost\n", testTenants},
		{"no keys", "{}\n", testTenants},
		{"zero rate", good, "tenants: {acme: {rate_per_second: 0, burst: 64}}"},
		{"burst below one full request", good, "tenants: {acme: {rate_per_second: 10, burst: 63}}"},
	}
	for _, tc := range tests {
		t.Run(tc.name, func(t *testing.T) {
			if _, err := parseAuthConfig([]byte(tc.keys), []byte(tc.tenants), 64); err == nil {
				t.Error("want an error")
			}
		})
	}
}

// fakeLimiter records calls and returns fixed answers.
type fakeLimiter struct {
	allowed bool
	wait    time.Duration
	err     error
	costs   []int
	tenants []string
}

func (f *fakeLimiter) allow(_ context.Context, tenant string, _ tenantLimit, cost int) (bool, time.Duration, error) {
	f.costs = append(f.costs, cost)
	f.tenants = append(f.tenants, tenant)
	return f.allowed, f.wait, f.err
}

func TestChargeTenant(t *testing.T) {
	tests := []struct {
		name           string
		limiter        *fakeLimiter
		wantStatus     int
		wantRetryAfter string
	}{
		{"allowed", &fakeLimiter{allowed: true}, 0, ""},
		{"limited, wait rounded up", &fakeLimiter{wait: 1200 * time.Millisecond}, 429, "2"},
		{"limited, short wait still says 1 s", &fakeLimiter{wait: 10 * time.Millisecond}, 429, "1"},
		{"redis error lets the request through", &fakeLimiter{err: errors.New("redis down")}, 0, ""},
	}
	for _, tc := range tests {
		t.Run(tc.name, func(t *testing.T) {
			withAuth(t, tc.limiter)
			errsBefore := testutil.ToFloat64(rateLimitErrors)
			limitedBefore := testutil.ToFloat64(admissionRejectedByReason.WithLabelValues(laneInteractive, "rate_limit"))
			req := httptest.NewRequest(http.MethodPost, "/v1/embed", nil)
			req = req.WithContext(context.WithValue(req.Context(), tenantKey{}, "acme"))
			rec := httptest.NewRecorder()
			apiErr := chargeTenant(rec, req, laneInteractive, 7)
			got := 0
			if apiErr != nil {
				got = apiErr.Status
				if apiErr.Code != "rate_limited" {
					t.Errorf("code %q", apiErr.Code)
				}
			}
			if got != tc.wantStatus || rec.Header().Get("Retry-After") != tc.wantRetryAfter {
				t.Errorf("status %d Retry-After %q, want %d %q", got, rec.Header().Get("Retry-After"), tc.wantStatus, tc.wantRetryAfter)
			}
			if len(tc.limiter.costs) != 1 || tc.limiter.costs[0] != 7 || tc.limiter.tenants[0] != "acme" {
				t.Errorf("limiter saw costs %v tenants %v, want [7] [acme]", tc.limiter.costs, tc.limiter.tenants)
			}
			if d := testutil.ToFloat64(rateLimitErrors) - errsBefore; (d == 1) != (tc.limiter.err != nil) {
				t.Errorf("error counter moved by %v", d)
			}
			limited := testutil.ToFloat64(admissionRejectedByReason.WithLabelValues(laneInteractive, "rate_limit")) - limitedBefore
			if (limited == 1) != (tc.wantStatus == 429) {
				t.Errorf("rate_limit rejections moved by %v", limited)
			}
		})
	}
}

// TestEmbedRateLimitedSkipsTheWorker: a 429 is decided before any cache or
// worker work, and the tenant is charged one token per text.
func TestEmbedRateLimitedSkipsTheWorker(t *testing.T) {
	server, calls := fakeWorker(t, 200, `{}`)
	defer server.Close()
	fl := &fakeLimiter{wait: time.Second}
	withAuth(t, fl)
	h := requireAPIKey(embedHandler)
	req := httptest.NewRequest(http.MethodPost, "/v1/embed", strings.NewReader(`{"texts":["a","b","c"]}`))
	req.Header.Set("Authorization", "Bearer key-acme-test")
	rec := httptest.NewRecorder()
	h(rec, req)
	if rec.Code != 429 {
		t.Fatalf("status %d, want 429: %s", rec.Code, rec.Body.String())
	}
	if *calls != 0 {
		t.Errorf("worker called %d times for a rate-limited request", *calls)
	}
	if len(fl.costs) != 1 || fl.costs[0] != 3 {
		t.Errorf("charged %v, want [3] (one per text)", fl.costs)
	}
}

// TestRedisTokenBucket runs the Lua script against a real Redis.
func TestRedisTokenBucket(t *testing.T) {
	requireRedis(t)
	ctx := context.Background()
	tenant := "test-bucket-" + newRequestID()
	other := tenant + "-other"
	defer redisClient.Del(ctx, rateLimitKeyPrefix+tenant, rateLimitKeyPrefix+other)
	l := newRedisLimiter(redisClient)
	limit := tenantLimit{RatePerSecond: 2, Burst: 5}

	for i := range 5 {
		ok, _, err := l.allow(ctx, tenant, limit, 1)
		if err != nil || !ok {
			t.Fatalf("call %d: ok=%v err=%v, want allowed (burst 5)", i+1, ok, err)
		}
	}
	ok, wait, err := l.allow(ctx, tenant, limit, 1)
	if err != nil || ok {
		t.Fatalf("6th call ok=%v err=%v, want limited", ok, err)
	}
	if wait <= 0 || wait > 600*time.Millisecond {
		t.Errorf("wait %v, want about 0.5 s (1 token at 2/s)", wait)
	}
	// A cost bigger than what's left is refused whole, not partly taken.
	if ok, _, _ := l.allow(ctx, tenant, limit, 3); ok {
		t.Error("cost 3 allowed from an empty bucket")
	}
	// Other tenants have their own bucket.
	if ok, _, _ := l.allow(ctx, other, limit, 5); !ok {
		t.Error("a second tenant was limited by the first one's bucket")
	}
	// The bucket refills at rate_per_second.
	time.Sleep(600 * time.Millisecond)
	if ok, _, _ := l.allow(ctx, tenant, limit, 1); !ok {
		t.Error("no token after 0.6 s at 2 tokens/s")
	}
	if ttl := redisClient.PTTL(ctx, rateLimitKeyPrefix+tenant).Val(); ttl <= 0 || ttl > 4*time.Second {
		t.Errorf("bucket key TTL %v, want about burst/rate + 1 s = 3.5 s", ttl)
	}
}

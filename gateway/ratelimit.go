package main

import (
	"context"
	"fmt"
	"strconv"
	"time"

	"github.com/redis/go-redis/v9"
)

// rateLimiter takes cost tokens from a tenant's bucket, or says how long to
// wait until it could.
type rateLimiter interface {
	allow(ctx context.Context, tenant string, limit tenantLimit, cost int) (bool, time.Duration, error)
}

// rateLimitKeyPrefix + tenant is a Redis hash {tokens, ts}.
const rateLimitKeyPrefix = "ratelimit:"

// tokenBucketScript refills and takes tokens in one atomic step, using
// Redis's clock so gateway replicas share one bucket. It returns
// {allowed (0/1), seconds to wait (string: Redis would truncate a number)}.
var tokenBucketScript = redis.NewScript(`
local t = redis.call('TIME')
local now = tonumber(t[1]) + tonumber(t[2]) / 1000000
local rate = tonumber(ARGV[1])
local burst = tonumber(ARGV[2])
local cost = tonumber(ARGV[3])
local b = redis.call('HMGET', KEYS[1], 'tokens', 'ts')
local tokens = tonumber(b[1])
local ts = tonumber(b[2])
if tokens == nil or ts == nil then
  tokens = burst
  ts = now
end
tokens = math.min(burst, tokens + math.max(0, now - ts) * rate)
local allowed = 0
local wait = 0
if tokens >= cost then
  tokens = tokens - cost
  allowed = 1
else
  wait = (cost - tokens) / rate
end
redis.call('HSET', KEYS[1], 'tokens', tostring(tokens), 'ts', tostring(now))
redis.call('PEXPIRE', KEYS[1], math.ceil(burst / rate * 1000) + 1000)
return {allowed, tostring(wait)}
`)

type redisLimiter struct{ client *redis.Client }

func newRedisLimiter(c *redis.Client) *redisLimiter { return &redisLimiter{client: c} }

func (l *redisLimiter) allow(ctx context.Context, tenant string, limit tenantLimit, cost int) (bool, time.Duration, error) {
	res, err := tokenBucketScript.Run(ctx, l.client, []string{rateLimitKeyPrefix + tenant},
		limit.RatePerSecond, limit.Burst, cost).Slice()
	if err != nil {
		return false, 0, err
	}
	if len(res) != 2 {
		return false, 0, fmt.Errorf("rate limit script returned %d values", len(res))
	}
	allowed, _ := res[0].(int64)
	waitStr, _ := res[1].(string)
	wait, err := strconv.ParseFloat(waitStr, 64)
	if err != nil {
		return false, 0, fmt.Errorf("rate limit script wait %q: %w", waitStr, err)
	}
	return allowed == 1, time.Duration(wait * float64(time.Second)), nil
}

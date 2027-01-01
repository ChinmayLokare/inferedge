// Smoke load test (M2 step 11): a short, steady load against a running stack,
// with pass/fail thresholds. CI runs it against Docker Compose (make smoke);
// k6 exits non-zero when a threshold is broken, which fails the job.
//
//   BASE_URL  gateway address (default http://localhost:8080)
//   API_KEY   the smoke tenant's key (make smoke reads it from secrets/api_keys.env)
//   RATE      requests per second (default 20)
//   DURATION  how long (default 30s)
//
// Thresholds: the latency SLO (p95 under 200 ms for /v1/embed), under 1%
// failed requests, and every response the right shape. The load is well
// under one worker's capacity (99.9 RPS), so a failure means a regression,
// not overload.
import http from "k6/http";
import { check } from "k6";

const BASE_URL = __ENV.BASE_URL || "http://localhost:8080";
const API_KEY = __ENV.API_KEY || "";
const RATE = parseInt(__ENV.RATE || "20", 10);
const DURATION = __ENV.DURATION || "30s";

export const options = {
  scenarios: {
    embed: {
      executor: "constant-arrival-rate",
      rate: RATE,
      timeUnit: "1s",
      duration: DURATION,
      preAllocatedVUs: 20,
      maxVUs: 100,
    },
  },
  thresholds: {
    "http_req_duration{route:embed}": ["p(95)<200"],
    http_req_failed: ["rate<0.01"],
    checks: ["rate>0.99"],
  },
};

const RUNNING_EXAMPLE = "Pump pressure dropped below threshold";

export function setup() {
  // The running example once, so the cache path is exercised too.
  const res = http.post(`${BASE_URL}/v1/embed`, JSON.stringify({ texts: [RUNNING_EXAMPLE] }), {
    headers: { "Content-Type": "application/json", Authorization: `Bearer ${API_KEY}` },
  });
  check(res, { "warm-up 200": (r) => r.status === 200 });
}

export default function () {
  // Unique texts, so every request reaches the worker (no cache hits).
  const text = `InferEdge smoke ${__VU}-${__ITER}-${Date.now()}`;
  const res = http.post(`${BASE_URL}/v1/embed`, JSON.stringify({ texts: [text] }), {
    headers: { "Content-Type": "application/json", Authorization: `Bearer ${API_KEY}` },
    tags: { route: "embed" },
  });
  check(res, {
    "status 200": (r) => r.status === 200,
    "one 384-dim embedding": (r) => {
      if (r.status !== 200) return false;
      const body = r.json();
      return body.embeddings.length === 1 && body.embeddings[0].length === 384;
    },
  });
}

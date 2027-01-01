from prometheus_client import Counter, Gauge, Histogram

INFERENCE_REQUESTS_TOTAL = Counter(
    "inference_requests_total",
    "Total number of inference requests processed by the worker",
)

INFERENCE_DURATION_SECONDS = Histogram(
    "inference_duration_seconds",
    "Time spent performing ONNX inference",
)

INFERENCE_BATCH_SIZE = Histogram(
    "inference_batch_size",
    "Number of requests processed in each inference batch",
    buckets=(1, 2, 4, 8, 12, 16),
)

INFERENCE_BATCH_WAIT_SECONDS = Histogram(
    "inference_batch_wait_seconds",
    "Time requests spend waiting before batch execution",
)

INFERENCE_QUEUE_DEPTH = Gauge(
    "inference_queue_depth",
    "Current number of requests waiting in the batching queue",
)

# New in M1 step 5; new metrics get the inferedge_ prefix.
# stage: "arrival" (already expired when it reached the worker), "queue"
# (expired while waiting for a batch) or "too_late" (step 6: not enough time
# left for a batch to finish). lane is "interactive" until M1 step 7.
DEADLINE_DROPPED_TOTAL = Counter(
    "inferedge_deadline_dropped_total",
    "Requests dropped because their deadline passed before inference",
    ["lane", "stage"],
)
# Create every lane and stage at 0 now: a series born at its first value is
# invisible to rate() and increase() for that first burst (M3 Problem 6).
for _lane in ("interactive", "bulk"):
    for _stage in ("arrival", "queue", "too_late"):
        DEADLINE_DROPPED_TOTAL.labels(lane=_lane, stage=_stage)

# New in M1 step 7 (lanes), names from design.md section 7.10.
LANE_QUEUE_DEPTH = Gauge(
    "inferedge_queue_depth",
    "Requests waiting in the batcher, by lane",
    ["lane"],
)

LANE_QUEUE_WAIT_SECONDS = Histogram(
    "inferedge_queue_wait_seconds",
    "Time from arrival to the start of the batch that computed it",
    ["lane", "model"],
)

LANE_BATCH_SIZE = Histogram(
    "inferedge_batch_size",
    "Items per inference batch",
    ["model", "lane"],
    buckets=(1, 2, 4, 8, 12, 16, 32, 64),
)

# New in M1 step 8 (jobs on Redis Streams).
JOBS_PENDING = Gauge(
    "inferedge_jobs_pending",
    "Job messages delivered to a worker and not yet acknowledged",
)

JOBS_COMPLETED_TOTAL = Counter(
    "inferedge_jobs_completed_total",
    "Jobs whose result was written and acknowledged",
)

JOBS_DEAD_TOTAL = Counter(
    "inferedge_jobs_dead_total",
    "Jobs moved to jobs:dead after max attempts or a missing payload",
)

# New in M1 step 10: the job-completion SLI (completed within 300 s of
# submission). Dead jobs are observed as +Inf, so they always count as bad.
JOB_DURATION_SECONDS = Histogram(
    "inferedge_job_duration_seconds",
    "Time from job submission to completion (dead jobs as +Inf)",
    buckets=(1, 5, 15, 30, 60, 120, 300, 600, 1800),
)

# New in M2 step 3: the wait the adaptive batcher chose for each batch.
BATCH_WAIT_CHOSEN_SECONDS = Histogram(
    "inferedge_batch_wait_chosen_seconds",
    "Wait the adaptive batcher chose after a batch's first item",
    ["model"],
    buckets=(0, 0.001, 0.002, 0.005, 0.01, 0.02, 0.05, 0.1),
)

package main

// gRPC transport to the worker (M2 step 5; proto/inferedge/v1/worker.proto).
// WORKER_TRANSPORT selects "http" (JSON /infer, the M1 path) or "grpc". On
// gRPC the request's context deadline is the gRPC deadline and otelgrpc puts
// the trace context in the metadata.

import (
	"context"
	"fmt"
	"net/http"
	"os"
	"time"

	"go.opentelemetry.io/contrib/instrumentation/google.golang.org/grpc/otelgrpc"
	"google.golang.org/grpc"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/credentials/insecure"
	"google.golang.org/grpc/status"

	inferedgev1 "github.com/ChinmayLokare/inferedge/gateway/gen/inferedgev1"
)

var (
	workerTransportMode = "http"
	grpcConn            *grpc.ClientConn
	grpcWorker          inferedgev1.WorkerClient
)

// initGRPC reads WORKER_TRANSPORT and, for "grpc", opens the shared client
// connection (it connects lazily, on the first call).
func initGRPC() error {
	workerTransportMode = os.Getenv("WORKER_TRANSPORT")
	if workerTransportMode == "" {
		workerTransportMode = "http"
	}
	if workerTransportMode != "grpc" {
		return nil
	}

	addr := os.Getenv("WORKER_GRPC_ADDR")
	if addr == "" {
		addr = "localhost:50051"
	}
	if grpcConn != nil {
		_ = grpcConn.Close()
	}
	// round_robin spreads calls over every address the name resolves to
	// (one per worker pod with dns:///<headless service>; workers.go). With
	// one address it behaves like the default pick_first.
	conn, err := grpc.NewClient(addr,
		grpc.WithTransportCredentials(insecure.NewCredentials()),
		grpc.WithDefaultServiceConfig(`{"loadBalancingConfig":[{"round_robin":{}}]}`),
		grpc.WithStatsHandler(otelgrpc.NewClientHandler()),
	)
	if err != nil {
		return fmt.Errorf("worker gRPC client for %s: %w", addr, err)
	}
	grpcConn = conn
	grpcWorker = inferedgev1.NewWorkerClient(conn)
	fmt.Printf("worker transport: gRPC to %s\n", addr)
	return nil
}

// callWorkerGRPC is callWorker over gRPC, with the same results and errors.
func callWorkerGRPC(ctx context.Context, lane string, texts []string) (*WorkerResponse, *apiError) {
	reply, err := grpcWorker.Infer(ctx, &inferedgev1.InferRequest{Texts: texts, Lane: lane})
	if err != nil {
		return nil, grpcCallError(ctx, lane, err, time.Now())
	}

	if len(reply.GetResults()) != len(texts) {
		return nil, &apiError{http.StatusBadGateway, "worker_error",
			fmt.Sprintf("worker returned %d embeddings for %d texts", len(reply.GetResults()), len(texts))}
	}

	worker := &WorkerResponse{
		Model:         reply.GetModel(),
		ModelVersion:  reply.GetModelVersion(),
		Normalization: reply.GetNormalization(),
		Results:       make([]WorkerResult, len(reply.GetResults())),
	}
	for i, r := range reply.GetResults() {
		embedding := make([]float64, len(r.GetEmbedding()))
		for j, v := range r.GetEmbedding() {
			embedding[j] = float64(v) // exact: the worker computes float32
		}
		worker.Results[i] = WorkerResult{
			Embedding:   embedding,
			BatchSize:   int(r.GetBatchSize()),
			InferenceMS: r.GetInferenceMs(),
			QueueWaitMS: r.GetQueueWaitMs(),
		}
	}
	return worker, nil
}

// grpcCallError maps a failed Infer call to the API error and the deadline
// stage. DeadlineExceeded is the gateway's own deadline ("waiting_for_worker")
// when the request's deadline has passed, else the worker dropped it
// ("worker"). The deadline time is checked, not only ctx.Err(): gRPC's timer
// can return DeadlineExceeded a moment before the context registers that its
// deadline passed, and the drop would be blamed on the worker (M4 Problem 2).
func grpcCallError(ctx context.Context, lane string, err error, now time.Time) *apiError {
	switch status.Code(err) {
	case codes.DeadlineExceeded:
		deadline, has := ctx.Deadline()
		if ctx.Err() != nil || (has && !now.Before(deadline)) {
			return deadlineError(lane, "waiting_for_worker")
		}
		return deadlineError(lane, "worker") // the worker dropped it
	case codes.Unavailable, codes.Canceled:
		return &apiError{http.StatusBadGateway, "worker_unavailable", fmt.Sprintf("worker unavailable: %v", err)}
	default:
		return &apiError{http.StatusBadGateway, "worker_error", fmt.Sprintf("worker error: %v", err)}
	}
}

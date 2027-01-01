package main

import (
	"context"
	"encoding/json"
	"net"
	"net/http"
	"testing"
	"time"

	"google.golang.org/grpc"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/status"

	inferedgev1 "github.com/ChinmayLokare/inferedge/gateway/gen/inferedgev1"
)

// fakeGRPCWorker answers Infer with [len(text), 0.1] per text, or with err,
// after delay; it records the deadline it saw.
type fakeGRPCWorker struct {
	inferedgev1.UnimplementedWorkerServer
	delay    time.Duration
	err      error
	deadline time.Time
	lanes    []string
}

func (f *fakeGRPCWorker) Infer(ctx context.Context, req *inferedgev1.InferRequest) (*inferedgev1.InferResponse, error) {
	f.deadline, _ = ctx.Deadline()
	f.lanes = append(f.lanes, req.GetLane())
	select {
	case <-time.After(f.delay):
	case <-ctx.Done():
		return nil, status.FromContextError(ctx.Err()).Err()
	}
	if f.err != nil {
		return nil, f.err
	}
	reply := &inferedgev1.InferResponse{Model: "test-model", ModelVersion: "v1", Normalization: "collapse_whitespace"}
	for _, t := range req.GetTexts() {
		reply.Results = append(reply.Results, &inferedgev1.Result{Embedding: []float32{float32(len(t)), 0.1}, BatchSize: int32(len(req.GetTexts()))})
	}
	return reply, nil
}

func startGRPCWorker(t *testing.T, f *fakeGRPCWorker) string {
	t.Helper()
	return startGRPCServer(t, f)
}

// startGRPCServer serves any fake worker on a free local port.
func startGRPCServer(t *testing.T, f inferedgev1.WorkerServer) string {
	t.Helper()
	lis, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	server := grpc.NewServer()
	inferedgev1.RegisterWorkerServer(server, f)
	go func() { _ = server.Serve(lis) }()
	t.Cleanup(server.Stop)
	return lis.Addr().String()
}

func useGRPC(t *testing.T, addr string) {
	t.Helper()
	t.Setenv("WORKER_TRANSPORT", "grpc")
	t.Setenv("WORKER_GRPC_ADDR", addr)
	setupGateway(t, "http://unused", false)
	t.Cleanup(func() {
		workerTransportMode = "http"
		currentModel.Store(nil)
	})
}

func TestGRPCTransportEmbeds(t *testing.T) {
	f := &fakeGRPCWorker{}
	useGRPC(t, startGRPCWorker(t, f))

	before := time.Now()
	rec := postJSON(embedHandler, "/v1/embed", `{"texts":["pump","fans"],"lane":"bulk","deadline_ms":2000}`)
	if rec.Code != http.StatusOK {
		t.Fatalf("status %d: %s", rec.Code, rec.Body.String())
	}
	var resp EmbedResponse
	_ = json.Unmarshal(rec.Body.Bytes(), &resp)

	if resp.Embeddings[0][0] != 4 || resp.Embeddings[1][0] != 4 || resp.Embeddings[0][1] != float64(float32(0.1)) {
		t.Errorf("embeddings = %v, want [len, float32(0.1)] in order", resp.Embeddings)
	}
	if resp.Model != (ModelRef{"test-model", "v1"}) || f.lanes[0] != laneBulk {
		t.Errorf("model %+v, lane %v", resp.Model, f.lanes)
	}
	if left := f.deadline.Sub(before); left < time.Second || left > 2100*time.Millisecond {
		t.Errorf("worker saw a deadline %v away, want about 2 s (the gRPC deadline)", left)
	}
}

func TestGRPCTransportErrors(t *testing.T) {
	tests := []struct {
		name      string
		worker    *fakeGRPCWorker
		body      string
		wantCode  int
		wantError string
		stage     string
	}{
		{"worker dropped it for its deadline", &fakeGRPCWorker{err: status.Error(codes.DeadlineExceeded, "deadline_exceeded")},
			`{"texts":["pump"]}`, http.StatusServiceUnavailable, "deadline_exceeded", "worker"},
		{"slow worker: client deadline", &fakeGRPCWorker{delay: 2 * time.Second},
			`{"texts":["pump"],"deadline_ms":100}`, http.StatusServiceUnavailable, "deadline_exceeded", "waiting_for_worker"},
		{"worker rejects the request", &fakeGRPCWorker{err: status.Error(codes.InvalidArgument, "blank")},
			`{"texts":["pump"]}`, http.StatusBadGateway, "worker_error", ""},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			useGRPC(t, startGRPCWorker(t, tt.worker))
			before := 0.0
			if tt.stage != "" {
				before = dropped(tt.stage)
			}

			rec := postJSON(embedHandler, "/v1/embed", tt.body)

			if rec.Code != tt.wantCode || decodeError(t, rec).Code != tt.wantError {
				t.Fatalf("got %d %s, want %d %s", rec.Code, rec.Body.String(), tt.wantCode, tt.wantError)
			}
			if tt.stage != "" && dropped(tt.stage) != before+1 {
				t.Errorf("%s drops +%v, want +1", tt.stage, dropped(tt.stage)-before)
			}
		})
	}
}

func TestGRPCTransportWorkerDown(t *testing.T) {
	lis, _ := net.Listen("tcp", "127.0.0.1:0")
	addr := lis.Addr().String()
	_ = lis.Close() // nothing listens here now
	useGRPC(t, addr)

	rec := postJSON(embedHandler, "/v1/embed", `{"texts":["pump"],"deadline_ms":2000}`)

	if rec.Code != http.StatusBadGateway || decodeError(t, rec).Code != "worker_unavailable" {
		t.Errorf("got %d %s, want 502 worker_unavailable", rec.Code, rec.Body.String())
	}
}

// pendingDeadlineCtx has a deadline, but its Err() is still nil: the moment
// between gRPC's timer firing and the context's own timer (M4 Problem 2).
type pendingDeadlineCtx struct {
	context.Context
	deadline time.Time
}

func (c pendingDeadlineCtx) Deadline() (time.Time, bool) { return c.deadline, true }
func (c pendingDeadlineCtx) Err() error                  { return nil }

func TestGRPCCallErrorStages(t *testing.T) {
	now := time.Date(2027, 1, 1, 12, 0, 0, 0, time.UTC)
	dl := status.Error(codes.DeadlineExceeded, "deadline")
	tests := []struct {
		name  string
		ctx   context.Context
		stage string
	}{
		{"deadline passed, context not yet told", pendingDeadlineCtx{context.Background(), now.Add(-time.Millisecond)}, "waiting_for_worker"},
		{"deadline exactly now", pendingDeadlineCtx{context.Background(), now}, "waiting_for_worker"},
		{"time left: the worker dropped it", pendingDeadlineCtx{context.Background(), now.Add(time.Second)}, "worker"},
		{"no deadline at all", context.Background(), "worker"},
	}
	for _, tc := range tests {
		t.Run(tc.name, func(t *testing.T) {
			before := dropped(tc.stage)
			if e := grpcCallError(tc.ctx, laneInteractive, dl, now); e.Code != "deadline_exceeded" {
				t.Fatalf("code %s", e.Code)
			}
			if dropped(tc.stage) != before+1 {
				t.Errorf("%s not counted", tc.stage)
			}
		})
	}
	if e := grpcCallError(context.Background(), laneInteractive, status.Error(codes.Unavailable, "x"), now); e.Code != "worker_unavailable" {
		t.Errorf("unavailable: %s", e.Code)
	}
}

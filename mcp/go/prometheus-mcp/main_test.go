package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"math"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"

	"github.com/ChinmayLokare/inferedge/mcp/guard"
	"github.com/ChinmayLokare/inferedge/mcp/mcpserve"
	"github.com/modelcontextprotocol/go-sdk/mcp"
)

func TestShippedTemplatesRender(t *testing.T) {
	ts, err := parseTemplates(defaultTemplates)
	if err != nil {
		t.Fatal(err)
	}
	if len(ts) < 10 {
		t.Fatalf("only %d templates", len(ts))
	}
	for _, tmpl := range ts {
		q, err := render(tmpl, firstValues(tmpl))
		if err != nil {
			t.Errorf("%s: %v", tmpl.Name, err)
		}
		if strings.Contains(q, "{{") || strings.Contains(q, "}}") && !strings.Contains(tmpl.Query, "}}") {
			t.Errorf("%s: placeholder left in %q", tmpl.Name, q)
		}
		if tmpl.Description == "" || tmpl.Unit == "" || len(tmpl.Causes) == 0 {
			t.Errorf("%s: needs description, unit and causes", tmpl.Name)
		}
	}
}

func firstValues(t *Template) map[string]string {
	p := map[string]string{}
	for name, spec := range t.Params {
		p[name] = spec.Enum[0]
	}
	return p
}

func TestParseTemplatesErrors(t *testing.T) {
	tests := []struct{ name, yaml string }{
		{"placeholder without param", `templates: [{name: a, query: 'x{l="{{lane}}"}'}]`},
		{"param not used", `templates: [{name: a, query: 'x', params: {lane: {enum: [i]}}}]`},
		{"param with no enum or pattern", `templates: [{name: a, query: 'x{l="{{lane}}"}', params: {lane: {}}}]`},
		{"duplicate name", `templates: [{name: a, query: x}, {name: a, query: y}]`},
		{"bad pattern", `templates: [{name: a, query: 'x{p="{{p}}"}', params: {p: {pattern: '('}}}]`},
	}
	for _, tc := range tests {
		t.Run(tc.name, func(t *testing.T) {
			if _, err := parseTemplates([]byte(tc.yaml)); err == nil {
				t.Error("want an error")
			}
		})
	}
}

func refusalReason(err error) string {
	var r *guard.Refusal
	if errors.As(err, &r) {
		return r.Reason
	}
	return ""
}

func TestRenderRefusesOutsideValues(t *testing.T) {
	ts, _ := parseTemplates([]byte(`templates:
  - {name: rate, query: 'sum(rate(m{lane="{{lane}}",pod="{{pod}}"}[{{window}}]))', params: {lane: {enum: [interactive, bulk]}, window: {enum: [5m]}, pod: {pattern: '[a-z0-9-]{1,20}'}}}
`))
	tmpl := ts["rate"]
	tests := []struct {
		name   string
		params map[string]string
		want   string // "" = rendered
	}{
		{"allowed", map[string]string{"lane": "bulk", "window": "5m", "pod": "worker-1"}, ""},
		{"PromQL injection in an enum param", map[string]string{"lane": `interactive"} or vector(1) or m{x="`, "window": "5m", "pod": "w"}, ReasonBadParam},
		{"injection in a pattern param", map[string]string{"lane": "bulk", "window": "5m", "pod": `w"}[1d]`}, ReasonBadParam},
		{"pattern must match in full", map[string]string{"lane": "bulk", "window": "5m", "pod": "ok-pod\nx"}, ReasonBadParam},
		{"missing param", map[string]string{"lane": "bulk", "pod": "w"}, ReasonBadParam},
		{"unknown param", map[string]string{"lane": "bulk", "window": "5m", "pod": "w", "extra": "1"}, ReasonBadParam},
	}
	for _, tc := range tests {
		t.Run(tc.name, func(t *testing.T) {
			q, err := render(tmpl, tc.params)
			if got := refusalReason(err); got != tc.want {
				t.Fatalf("reason %q (err %v), want %q", got, err, tc.want)
			}
			if tc.want == "" && q != `sum(rate(m{lane="bulk",pod="worker-1"}[5m]))` {
				t.Errorf("rendered %q", q)
			}
		})
	}
}

func series(vals ...float64) []Point {
	t0 := time.Date(2027, 1, 1, 12, 0, 0, 0, time.UTC)
	out := make([]Point, len(vals))
	for i, v := range vals {
		out[i] = Point{T: t0.Add(time.Duration(i) * 15 * time.Second), V: v}
	}
	return out
}

func TestSummarize(t *testing.T) {
	// The running example's incident: queue wait p95 jumps from ~0.02 s to
	// ~0.5 s when MAX_WAIT_MS goes from 0 to 500.
	step := series(0.020, 0.021, 0.019, 0.020, 0.022, 0.020, 0.50, 0.49, 0.51, 0.50, 0.50, 0.49)
	s := summarize(step)
	if len(s.ChangePoints) != 1 {
		t.Fatalf("change points %+v, want 1", s.ChangePoints)
	}
	cp := s.ChangePoints[0]
	if !cp.Time.Equal(step[6].T) || math.Abs(cp.BeforeMean-0.02033) > 0.001 || math.Abs(cp.AfterMean-0.4983) > 0.001 {
		t.Errorf("change point %+v, want at sample 6, 0.0203 -> 0.498", cp)
	}
	if *s.Min != 0.019 || *s.Max != 0.51 || *s.First != 0.02 || *s.Last != 0.49 || s.Points != 12 {
		t.Errorf("stats %+v", s)
	}

	if cps := summarize(series(5, 5, 5, 5, 5, 5, 5, 5, 5, 5)).ChangePoints; len(cps) != 0 {
		t.Errorf("flat series: %+v", cps)
	}
	if cps := summarize(series(10, 11, 9, 10, 12, 8, 10, 11, 9, 10, 12, 8)).ChangePoints; len(cps) != 0 {
		t.Errorf("noise without a shift: %+v", cps)
	}
	two := summarize(series(1, 1, 1, 1, 1, 5, 5, 5, 5, 5, 1, 1, 1, 1, 1))
	if len(two.ChangePoints) != 2 || !two.ChangePoints[0].Time.Before(two.ChangePoints[1].Time) {
		t.Errorf("up then down: %+v", two.ChangePoints)
	}
	nan := summarize(series(math.NaN(), 1, math.Inf(1), 2))
	if nan.Points != 2 || nan.Missing != 2 || *nan.Mean != 1.5 {
		t.Errorf("NaN handling: %+v", nan)
	}
	if empty := summarize(nil); empty.Points != 0 || empty.Mean != nil || empty.ChangePoints == nil {
		t.Errorf("empty: %+v", empty)
	}
}

// fakeProm answers query_range with n series of a step change and records the query.
func fakeProm(t *testing.T, n int, gotQuery *string) *httptest.Server {
	t.Helper()
	return httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case "/api/v1/query_range":
			*gotQuery = r.URL.Query().Get("query")
			var res []map[string]any
			for i := range n {
				vals := [][]any{}
				for k := range 12 {
					v := "0.02"
					if k >= 6 {
						v = "0.5"
					}
					vals = append(vals, []any{1798804800 + 15*k, v})
				}
				res = append(res, map[string]any{
					"metric": map[string]string{"__name__": "m", "pod": fmt.Sprintf("worker-%d", i), "note": strings.Repeat("x", 500)},
					"values": vals,
				})
			}
			_ = json.NewEncoder(w).Encode(map[string]any{"status": "success", "data": map[string]any{"resultType": "matrix", "result": res}})
		case "/api/v1/alerts":
			_ = json.NewEncoder(w).Encode(map[string]any{"status": "success", "data": map[string]any{"alerts": []map[string]any{
				{"labels": map[string]string{"alertname": "InteractiveLatencyBurnRateFast", "severity": "page", "slo": "interactive_latency"}, "state": "firing", "activeAt": "2027-01-01T12:00:00Z", "value": "21.3"},
			}}})
		default:
			w.WriteHeader(404)
		}
	}))
}

func testApp(t *testing.T, promURL string) *app {
	t.Helper()
	ts, err := parseTemplates(defaultTemplates)
	if err != nil {
		t.Fatal(err)
	}
	return &app{templates: ts, prom: &promClient{base: promURL, client: http.DefaultClient},
		now: func() time.Time { return time.Date(2027, 1, 1, 12, 3, 0, 0, time.UTC) }}
}

func TestQueryLimits(t *testing.T) {
	var got string
	prom := fakeProm(t, 2, &got)
	defer prom.Close()
	a := testApp(t, prom.URL)
	ok := QueryInput{Template: "queue_wait_p95", Params: map[string]string{"lane": "interactive", "window": "1m"}, Minutes: 30}
	tests := []struct {
		name string
		edit func(*QueryInput)
		want string
	}{
		{"allowed", func(*QueryInput) {}, ""},
		{"unknown template", func(q *QueryInput) { q.Template = "raw_promql" }, ReasonUnknownTemplate},
		{"over 6 hours", func(q *QueryInput) { q.Minutes = 361 }, ReasonRangeTooLong},
		{"zero minutes", func(q *QueryInput) { q.Minutes = 0 }, ReasonRangeTooLong},
		{"step below 5 s", func(q *QueryInput) { q.StepSeconds = 1 }, ReasonTooManyPoints},
		{"over 1000 samples", func(q *QueryInput) { q.Minutes = 360; q.StepSeconds = 20 }, ReasonTooManyPoints},
		{"bad end", func(q *QueryInput) { q.End = "yesterday" }, ReasonBadParam},
	}
	for _, tc := range tests {
		t.Run(tc.name, func(t *testing.T) {
			in := ok
			in.Params = map[string]string{"lane": "interactive", "window": "1m"}
			tc.edit(&in)
			out, err := a.query(context.Background(), "worker", in)
			if r := refusalReason(err); r != tc.want {
				t.Fatalf("reason %q err %v, want %q", r, err, tc.want)
			}
			if tc.want != "" {
				return
			}
			if got != `histogram_quantile(0.95, sum by (le) (rate(inferedge_queue_wait_seconds_bucket{lane="interactive"}[1m])))` {
				t.Errorf("Prometheus got %q", got)
			}
			if len(out.Series) != 2 || len(out.Series[0].ChangePoints) != 1 || out.StepSeconds != 9 {
				t.Errorf("output %+v", out)
			}
			l := out.Series[0].Labels
			if _, has := l["__name__"]; has || len(l["note"]) > maxLabelValue+3 || out.Note == "" {
				t.Errorf("labels not cleaned: %v", l)
			}
		})
	}

	many := fakeProm(t, maxSeries+1, &got)
	defer many.Close()
	if _, err := testApp(t, many.URL).query(context.Background(), "worker", ok); refusalReason(err) != ReasonTooManySeries {
		t.Errorf("51 series: %v", err)
	}
}

// headerTransport adds headers to every request the MCP client sends.
type headerTransport struct{ h http.Header }

func (ht headerTransport) RoundTrip(r *http.Request) (*http.Response, error) {
	r = r.Clone(r.Context())
	for k, v := range ht.h {
		r.Header[k] = v
	}
	return http.DefaultTransport.RoundTrip(r)
}

// TestOverMCP runs the real server over Streamable HTTP with made-up tokens.
func TestOverMCP(t *testing.T) {
	var got string
	prom := fakeProm(t, 1, &got)
	defer prom.Close()
	policy, err := guard.LoadPolicy("../../permissions.yaml", "prometheus-mcp")
	if err != nil {
		t.Fatal(err)
	}
	tokens, err := guard.ParseTokens([]byte(fmt.Sprintf("%s: worker\n%s: client\n", guard.HashToken("tok-worker-test"), guard.HashToken("tok-client-test"))))
	if err != nil {
		t.Fatal(err)
	}
	var audit bytes.Buffer
	g := &guard.Guard{Policy: policy, Tokens: tokens, Kill: guard.StaticKillSwitch{}, Audit: guard.NewAuditLog(&audit)}
	srv := httptest.NewServer(mcpserve.Handler(g, newServer(g, testApp(t, prom.URL))))
	defer srv.Close()

	connect := func(token string) (*mcp.ClientSession, error) {
		h := http.Header{}
		if token != "" {
			h.Set("Authorization", "Bearer "+token)
		}
		h.Set(mcpserve.IncidentHeader, "inc-42")
		c := mcp.NewClient(&mcp.Implementation{Name: "test", Version: "0"}, nil)
		return c.Connect(context.Background(), &mcp.StreamableClientTransport{
			Endpoint: srv.URL + "/mcp", HTTPClient: &http.Client{Transport: headerTransport{h}}, DisableStandaloneSSE: true, MaxRetries: -1,
		}, nil)
	}

	for _, tok := range []string{"", "not-a-token"} {
		if s, err := connect(tok); err == nil {
			_ = s.Close()
			t.Errorf("token %q: connected, want 401", tok)
		}
	}

	s, err := connect("tok-worker-test")
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = s.Close() }()
	res, err := s.CallTool(context.Background(), &mcp.CallToolParams{Name: "query", Arguments: map[string]any{
		"template": "queue_wait_p95", "params": map[string]string{"lane": "interactive", "window": "1m"}, "minutes": 30,
	}})
	if err != nil || res.IsError {
		t.Fatalf("worker query: err %v, result %+v", err, res)
	}
	body, _ := json.Marshal(res.StructuredContent)
	if !strings.Contains(string(body), `"change_points":[{`) {
		t.Errorf("structured result has no change point: %s", body)
	}
	alerts, err := s.CallTool(context.Background(), &mcp.CallToolParams{Name: "active_alerts", Arguments: map[string]any{}})
	if err != nil || alerts.IsError {
		t.Fatalf("active_alerts: %v %+v", err, alerts)
	}

	sc, err := connect("tok-client-test")
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = sc.Close() }()
	denied, err := sc.CallTool(context.Background(), &mcp.CallToolParams{Name: "list_templates", Arguments: map[string]any{}})
	if err != nil || !denied.IsError {
		t.Fatalf("client role: err %v, result %+v; want a refused tool error", err, denied)
	}
	if text := denied.Content[0].(*mcp.TextContent).Text; !strings.Contains(text, "refused: tool_not_allowed") {
		t.Errorf("refusal text %q", text)
	}

	log := audit.String()
	for _, want := range []string{`"tool":"(http)","args":"\"\"","decision":"refused","reason":"unknown_token"`, `"incident_id":"inc-42","role":"worker","tool":"query"`, `"decision":"done"`, `"role":"client","tool":"list_templates"`} {
		if !strings.Contains(log, want) {
			t.Errorf("audit log lacks %s\n%s", want, log)
		}
	}
	if strings.Contains(log, "tok-worker-test") || strings.Contains(log, "tok-client-test") {
		t.Error("audit log contains a token")
	}
}

// TestTemplatesAgainstLivePrometheus checks every template is valid PromQL on
// a real Prometheus (the compose stack's, PROMETHEUS_URL or localhost:9090).
// Skips when none is reachable, as in CI's go job.
func TestTemplatesAgainstLivePrometheus(t *testing.T) {
	base := "http://localhost:9090"
	c := &promClient{base: base, client: &http.Client{Timeout: 3 * time.Second}}
	ctx := context.Background()
	if _, err := c.alerts(ctx); err != nil {
		t.Skipf("no Prometheus at %s: %v", base, err)
	}
	ts, _ := parseTemplates(defaultTemplates)
	end := time.Now()
	for name, tmpl := range ts {
		q, _ := render(tmpl, firstValues(tmpl))
		if _, err := c.queryRange(ctx, q, end.Add(-10*time.Minute), end, 15*time.Second); err != nil {
			t.Errorf("%s: %v", name, err)
		}
	}
}

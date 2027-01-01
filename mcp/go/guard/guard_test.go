package guard

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"go.yaml.in/yaml/v3"
)

type sharedCases struct {
	Tokens map[string]string `yaml:"tokens"`
	Cases  []struct {
		Name   string `yaml:"name"`
		Server string `yaml:"server"`
		Token  string `yaml:"token"`
		Tool   string `yaml:"tool"`
		Writes string `yaml:"writes"` // enabled, disabled or error
		Want   string `yaml:"want"`   // allowed or a refusal reason
	} `yaml:"cases"`
}

func testTokens(t *testing.T, plain map[string]string) *Tokens {
	t.Helper()
	hashed := map[string]string{}
	for tok, role := range plain {
		hashed[HashToken(tok)] = role
	}
	data, err := yaml.Marshal(hashed)
	if err != nil {
		t.Fatal(err)
	}
	toks, err := ParseTokens(data)
	if err != nil {
		t.Fatal(err)
	}
	return toks
}

// TestSharedCases runs mcp/testdata/guard_cases.yaml against the real
// mcp/permissions.yaml. The Python guard runs the same file.
func TestSharedCases(t *testing.T) {
	raw, err := os.ReadFile(filepath.Join("..", "..", "testdata", "guard_cases.yaml"))
	if err != nil {
		t.Fatal(err)
	}
	var sc sharedCases
	if err := yaml.Unmarshal(raw, &sc); err != nil {
		t.Fatal(err)
	}
	if len(sc.Cases) == 0 {
		t.Fatal("no shared cases loaded")
	}
	tokens := testTokens(t, sc.Tokens)
	for _, tc := range sc.Cases {
		t.Run(tc.Name, func(t *testing.T) {
			policy, err := LoadPolicy(filepath.Join("..", "..", "permissions.yaml"), tc.Server)
			if err != nil {
				t.Fatal(err)
			}
			kill := StaticKillSwitch{Enabled: tc.Writes == "enabled"}
			if tc.Writes == "error" {
				kill.Err = errors.New("configmap unreachable")
			}
			var log bytes.Buffer
			g := &Guard{Policy: policy, Tokens: tokens, Kill: kill, Audit: NewAuditLog(&log)}
			ran := false
			_, err = g.Run(context.Background(), Call{Token: tc.Token, Tool: tc.Tool, Args: map[string]any{"x": 1}},
				func(context.Context, string) (any, error) { ran = true; return "ok", nil })
			got := "allowed"
			var ref *Refusal
			if errors.As(err, &ref) {
				got = ref.Reason
			} else if err != nil {
				t.Fatalf("unexpected error: %v", err)
			}
			if got != tc.Want {
				t.Errorf("got %s, want %s", got, tc.Want)
			}
			if ran != (tc.Want == "allowed") {
				t.Errorf("tool ran = %v for outcome %s", ran, got)
			}
			if tc.Token != "" && strings.Contains(log.String(), tc.Token) {
				t.Errorf("audit log contains the caller's token")
			}
		})
	}
}

func testGuard(t *testing.T, w *bytes.Buffer, kill KillSwitch) *Guard {
	t.Helper()
	policy, err := ParsePolicy([]byte(`servers: {k8s-mcp: {roles: {experiment: [get, scale]}, writes: [scale]}}`), "k8s-mcp")
	if err != nil {
		t.Fatal(err)
	}
	return &Guard{Policy: policy, Tokens: testTokens(t, map[string]string{"tok-exp": "experiment"}), Kill: kill, Audit: NewAuditLog(w)}
}

func auditLines(t *testing.T, b *bytes.Buffer) []AuditEntry {
	t.Helper()
	var out []AuditEntry
	for _, line := range strings.Split(strings.TrimSpace(b.String()), "\n") {
		if line == "" {
			continue
		}
		var e AuditEntry
		if err := json.Unmarshal([]byte(line), &e); err != nil {
			t.Fatalf("bad audit line %q: %v", line, err)
		}
		out = append(out, e)
	}
	return out
}

func TestAuditLinesPerOutcome(t *testing.T) {
	tests := []struct {
		name      string
		token     string
		fnErr     error
		decisions []string
		result    string
		reason    string
	}{
		{"refused call writes one line", "wrong", nil, []string{"refused"}, "", ReasonUnknownToken},
		{"allowed call writes before and after", "tok-exp", nil, []string{"allowed", "done"}, "ok", ""},
		{"tool error is recorded", "tok-exp", errors.New("boom"), []string{"allowed", "done"}, "error", ""},
		{"tool's own refusal is recorded", "tok-exp", Refuse("namespace_not_allowed", "inferedge"), []string{"allowed", "refused"}, "", "namespace_not_allowed"},
	}
	for _, tc := range tests {
		t.Run(tc.name, func(t *testing.T) {
			var buf bytes.Buffer
			g := testGuard(t, &buf, StaticKillSwitch{Enabled: true})
			_, _ = g.Run(context.Background(), Call{Token: tc.token, Tool: "scale", IncidentID: "inc-1", Args: map[string]int{"replicas": 2}},
				func(context.Context, string) (any, error) { return nil, tc.fnErr })
			lines := auditLines(t, &buf)
			if len(lines) != len(tc.decisions) {
				t.Fatalf("got %d audit lines, want %d: %s", len(lines), len(tc.decisions), buf.String())
			}
			for i, d := range tc.decisions {
				if lines[i].Decision != d {
					t.Errorf("line %d decision %q, want %q", i, lines[i].Decision, d)
				}
				if lines[i].IncidentID != "inc-1" || lines[i].Tool != "scale" || lines[i].Server != "k8s-mcp" {
					t.Errorf("line %d missing fields: %+v", i, lines[i])
				}
			}
			last := lines[len(lines)-1]
			if last.Result != tc.result || last.Reason != tc.reason {
				t.Errorf("last line result=%q reason=%q, want %q %q", last.Result, last.Reason, tc.result, tc.reason)
			}
			if !strings.Contains(last.Args, `"replicas":2`) {
				t.Errorf("args not recorded: %s", last.Args)
			}
		})
	}
}

type failingWriter struct{}

func (failingWriter) Write([]byte) (int, error) { return 0, errors.New("disk full") }

func TestUnwritableAuditLogBlocksTheCall(t *testing.T) {
	policy, _ := ParsePolicy([]byte(`servers: {s: {roles: {r: [scale]}, writes: [scale]}}`), "s")
	g := &Guard{Policy: policy, Tokens: testTokens(t, map[string]string{"tok": "r"}), Kill: StaticKillSwitch{Enabled: true}, Audit: NewAuditLog(failingWriter{})}
	ran := false
	_, err := g.Run(context.Background(), Call{Token: "tok", Tool: "scale"}, func(context.Context, string) (any, error) { ran = true; return nil, nil })
	if ran || err == nil {
		t.Fatalf("ran=%v err=%v: a call that can't be audited must not run", ran, err)
	}
}

func TestAuditArgsTruncated(t *testing.T) {
	got := auditArgs(map[string]string{"text": strings.Repeat("a", 5000)})
	if len(got) > MaxAuditArgsBytes+20 || !strings.HasSuffix(got, "<truncated>") {
		t.Errorf("args not cut: %d bytes", len(got))
	}
}

func TestParsePolicyErrors(t *testing.T) {
	tests := []struct{ name, yaml, server string }{
		{"unknown server", `servers: {a: {roles: {r: [x]}}}`, "b"},
		{"write tool granted to nobody", `servers: {a: {roles: {r: [x]}, writes: [y]}}`, "a"},
		{"not yaml", `servers: [`, "a"},
	}
	for _, tc := range tests {
		t.Run(tc.name, func(t *testing.T) {
			if _, err := ParsePolicy([]byte(tc.yaml), tc.server); err == nil {
				t.Error("want an error")
			}
		})
	}
}

func TestParseTokensRejectsBadHashes(t *testing.T) {
	for _, data := range []string{`{abc: worker}`, `{` + strings.Repeat("z", 64) + `: worker}`, `{` + HashToken("x") + `: ""}`} {
		if _, err := ParseTokens([]byte(data)); err == nil {
			t.Errorf("accepted %s", data)
		}
	}
}

func TestConfigMapKillSwitch(t *testing.T) {
	dir := t.TempDir()
	tokenPath := filepath.Join(dir, "token")
	if err := os.WriteFile(tokenPath, []byte("sa-token\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	tests := []struct {
		name    string
		status  int
		body    string
		want    bool
		wantErr bool
	}{
		{"enabled", 200, `{"data":{"writes_enabled":"true"}}`, true, false},
		{"disabled", 200, `{"data":{"writes_enabled":"false"}}`, false, false},
		{"other value means disabled", 200, `{"data":{"writes_enabled":"yes"}}`, false, false},
		{"missing key means disabled", 200, `{"data":{}}`, false, false},
		{"missing configmap is an error", 404, `{}`, false, true},
		{"forbidden is an error", 403, `{}`, false, true},
		{"garbage is an error", 200, `not json`, false, true},
	}
	for _, tc := range tests {
		t.Run(tc.name, func(t *testing.T) {
			srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				if r.Header.Get("Authorization") != "Bearer sa-token" || r.URL.Path != "/api/v1/namespaces/autopilot/configmaps/mcp-kill-switch" {
					w.WriteHeader(401)
					return
				}
				w.WriteHeader(tc.status)
				_, _ = w.Write([]byte(tc.body))
			}))
			defer srv.Close()
			k := &ConfigMapKillSwitch{BaseURL: srv.URL, Namespace: "autopilot", Name: "mcp-kill-switch", TokenPath: tokenPath, Client: srv.Client()}
			got, err := k.WritesEnabled(context.Background())
			if (err != nil) != tc.wantErr || got != tc.want {
				t.Errorf("got %v, %v; want %v, error=%v", got, err, tc.want, tc.wantErr)
			}
		})
	}
}

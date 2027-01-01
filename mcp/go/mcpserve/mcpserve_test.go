package mcpserve

import (
	"net/http"
	"testing"

	"github.com/ChinmayLokare/inferedge/mcp/guard"
)

func TestBearerToken(t *testing.T) {
	tests := map[string]string{"Bearer abc": "abc", "bearer abc": "", "Basic abc": "", "": "", "Bearer ": ""}
	for header, want := range tests {
		h := http.Header{}
		if header != "" {
			h.Set("Authorization", header)
		}
		if got := BearerToken(h); got != want {
			t.Errorf("%q: got %q, want %q", header, got, want)
		}
	}
}

func TestKillSwitchFromEnv(t *testing.T) {
	on, err := killSwitchFromEnv("on")
	if err != nil || on != (guard.StaticKillSwitch{Enabled: true}) {
		t.Errorf("on: %v %v", on, err)
	}
	off, err := killSwitchFromEnv("off")
	if err != nil || off != (guard.StaticKillSwitch{Enabled: false}) {
		t.Errorf("off: %v %v", off, err)
	}
	for _, bad := range []string{"yes", "configmap:", "configmap:ns", "configmap:/name", "configmap:ns/"} {
		if _, err := killSwitchFromEnv(bad); err == nil {
			t.Errorf("%q accepted", bad)
		}
	}
	// Outside a cluster the ServiceAccount files are missing, so the default
	// (and any configmap:...) fails to build: the server won't start.
	if _, err := killSwitchFromEnv(""); err == nil {
		t.Error("default kill switch built outside a cluster")
	}
}

// Package mcpserve connects the guard to the MCP Go SDK: it reads the caller's
// token and incident ID from HTTP headers, wraps every tool in guard.Run, and
// builds a guard from environment settings. The permission logic itself stays
// in package guard, which has no SDK imports.
package mcpserve

import (
	"context"
	"errors"
	"fmt"
	"log"
	"net/http"
	"os"
	"strings"
	"time"

	"github.com/ChinmayLokare/inferedge/mcp/guard"
	"github.com/modelcontextprotocol/go-sdk/mcp"
)

// IncidentHeader carries the Autopilot incident ID into the audit log.
const IncidentHeader = "X-Incident-Id"

// BearerToken returns the token from an Authorization header, or "".
func BearerToken(h http.Header) string {
	token, ok := strings.CutPrefix(h.Get("Authorization"), "Bearer ")
	if !ok {
		return ""
	}
	return token
}

func headerOf(req *mcp.CallToolRequest) http.Header {
	if req == nil || req.Extra == nil || req.Extra.Header == nil {
		return http.Header{}
	}
	return req.Extra.Header
}

// Guarded wraps a tool so every call goes through g.Run: token, role, kill
// switch (for write tools) and audit log. fn gets the caller's role; a
// *guard.Refusal from fn is audited as refused. A refused call reaches the
// caller as a tool error whose text starts with "refused: <reason>".
func Guarded[In, Out any](g *guard.Guard, name string, fn func(ctx context.Context, role string, in In) (Out, error)) mcp.ToolHandlerFor[In, Out] {
	return func(ctx context.Context, req *mcp.CallToolRequest, in In) (*mcp.CallToolResult, Out, error) {
		h := headerOf(req)
		call := guard.Call{Token: BearerToken(h), Tool: name, IncidentID: truncate(h.Get(IncidentHeader), 64), Args: in}
		var zero Out
		out, err := g.Run(ctx, call, func(ctx context.Context, role string) (any, error) { return fn(ctx, role, in) })
		if err != nil {
			return nil, zero, err
		}
		typed, ok := out.(Out)
		if !ok {
			return nil, zero, fmt.Errorf("%s: internal result type %T", name, out)
		}
		return nil, typed, nil
	}
}

// RequireKnownToken answers 401 before any MCP processing unless the request
// carries a token of some known role. Which tools that role may call is still
// checked per call by the guard.
func RequireKnownToken(g *guard.Guard, next http.Handler) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if _, ok := g.Tokens.Role(BearerToken(r.Header)); !ok {
			_ = g.Audit.Write(guard.AuditEntry{
				Time: time.Now().UTC(), Server: g.Policy.Server, Tool: "(http)",
				IncidentID: truncate(r.Header.Get(IncidentHeader), 64), Args: `""`,
				Decision: guard.DecisionRefused, Reason: guard.ReasonUnknownToken,
			})
			w.Header().Set("WWW-Authenticate", `Bearer realm="inferedge-mcp"`)
			http.Error(w, "unauthorized", http.StatusUnauthorized)
			return
		}
		next.ServeHTTP(w, r)
	})
}

// Handler serves server over stateless Streamable HTTP at /mcp, behind
// RequireKnownToken, plus an open /healthz.
func Handler(g *guard.Guard, server *mcp.Server) http.Handler {
	mux := http.NewServeMux()
	h := mcp.NewStreamableHTTPHandler(func(*http.Request) *mcp.Server { return server },
		&mcp.StreamableHTTPOptions{Stateless: true, JSONResponse: true})
	mux.Handle("/mcp", RequireKnownToken(g, h))
	mux.HandleFunc("/healthz", func(w http.ResponseWriter, _ *http.Request) { _, _ = w.Write([]byte("ok\n")) })
	return mux
}

// GuardFromEnv builds the guard for one server:
//
//	PERMISSIONS_FILE  mcp/permissions.yaml
//	TOKENS_FILE       YAML map of token SHA-256 -> role (a mounted Secret)
//	AUDIT_LOG         append-only JSON-lines file (on the server's volume)
//	KILL_SWITCH       "configmap:<namespace>/<name>" (in cluster), or "on" /
//	                  "off" for local use; default configmap:autopilot/mcp-kill-switch
//
// Anything missing is an error: a server that can't check permissions
// doesn't start.
func GuardFromEnv(server string) (*guard.Guard, error) {
	policy, err := guard.LoadPolicy(os.Getenv("PERMISSIONS_FILE"), server)
	if err != nil {
		return nil, fmt.Errorf("PERMISSIONS_FILE: %w", err)
	}
	tokens, err := guard.LoadTokens(os.Getenv("TOKENS_FILE"))
	if err != nil {
		return nil, fmt.Errorf("TOKENS_FILE: %w", err)
	}
	path := os.Getenv("AUDIT_LOG")
	if path == "" {
		return nil, errors.New("AUDIT_LOG is not set")
	}
	f, err := os.OpenFile(path, os.O_APPEND|os.O_CREATE|os.O_WRONLY, 0o600)
	if err != nil {
		return nil, fmt.Errorf("AUDIT_LOG: %w", err)
	}
	kill, err := killSwitchFromEnv(os.Getenv("KILL_SWITCH"))
	if err != nil {
		return nil, err
	}
	return &guard.Guard{Policy: policy, Tokens: tokens, Kill: kill, Audit: guard.NewAuditLog(f)}, nil
}

func killSwitchFromEnv(v string) (guard.KillSwitch, error) {
	switch v {
	case "on":
		log.Println("KILL_SWITCH=on: write tools enabled by a fixed setting (local use only)")
		return guard.StaticKillSwitch{Enabled: true}, nil
	case "off":
		return guard.StaticKillSwitch{Enabled: false}, nil
	case "":
		v = "configmap:autopilot/mcp-kill-switch"
	}
	ref, ok := strings.CutPrefix(v, "configmap:")
	ns, name, found := strings.Cut(ref, "/")
	if !ok || !found || ns == "" || name == "" {
		return nil, fmt.Errorf("KILL_SWITCH %q: want configmap:<namespace>/<name>, on or off", v)
	}
	return guard.NewInClusterKillSwitch(ns, name)
}

func truncate(s string, n int) string {
	if len(s) > n {
		return s[:n]
	}
	return s
}

package guard

import (
	"context"
	"errors"
	"fmt"
	"time"
)

// Refusal reasons. They are stable strings: tests, the audit log and
// Autopilot's failure handling match on them.
const (
	ReasonUnknownToken         = "unknown_token"
	ReasonToolNotAllowed       = "tool_not_allowed"
	ReasonWritesDisabled       = "writes_disabled"
	ReasonKillSwitchUnreadable = "kill_switch_unreadable"
)

// Audit decisions.
const (
	DecisionRefused = "refused"
	DecisionAllowed = "allowed" // written before the tool runs
	DecisionDone    = "done"    // written after, with the result
)

// Refusal is returned when a call is refused. Servers also return it from
// their own argument checks (namespace, key, range), so those refusals are
// audited the same way.
type Refusal struct {
	Reason string
	Detail string
}

func (r *Refusal) Error() string {
	if r.Detail == "" {
		return "refused: " + r.Reason
	}
	return "refused: " + r.Reason + ": " + r.Detail
}

// Refuse builds a Refusal for a server-side argument check.
func Refuse(reason, detail string) error { return &Refusal{Reason: reason, Detail: detail} }

// Call is one tool call as the guard sees it.
type Call struct {
	Token      string
	Tool       string
	IncidentID string
	Args       any
}

// Guard checks every call against the policy, tokens and kill switch, and
// writes every outcome to the audit log.
type Guard struct {
	Policy *Policy
	Tokens *Tokens
	Kill   KillSwitch
	Audit  *AuditLog
	Now    func() time.Time
}

// Authorize returns the caller's role, or a *Refusal.
func (g *Guard) Authorize(ctx context.Context, token, tool string) (string, error) {
	role, ok := g.Tokens.Role(token)
	if !ok {
		return "", &Refusal{Reason: ReasonUnknownToken}
	}
	if !g.Policy.Allowed(role, tool) {
		return role, &Refusal{Reason: ReasonToolNotAllowed, Detail: role + " may not call " + tool}
	}
	if g.Policy.IsWrite(tool) {
		enabled, err := g.Kill.WritesEnabled(ctx)
		if err != nil {
			return role, &Refusal{Reason: ReasonKillSwitchUnreadable, Detail: err.Error()}
		}
		if !enabled {
			return role, &Refusal{Reason: ReasonWritesDisabled}
		}
	}
	return role, nil
}

// Run authorizes the call, runs fn with the caller's role if allowed, and
// audits it. An allowed call writes two lines: "allowed" before fn runs and
// "done" (or "refused", if fn's own checks refuse) after. If the first line
// can't be written, fn doesn't run: nothing happens unrecorded.
func (g *Guard) Run(ctx context.Context, c Call, fn func(ctx context.Context, role string) (any, error)) (any, error) {
	now := time.Now
	if g.Now != nil {
		now = g.Now
	}
	start := now()
	entry := AuditEntry{Time: start.UTC(), Server: g.Policy.Server, IncidentID: c.IncidentID, Tool: c.Tool, Args: auditArgs(c.Args)}
	role, err := g.Authorize(ctx, c.Token, c.Tool)
	entry.Role = role
	var ref *Refusal
	if errors.As(err, &ref) {
		entry.Decision, entry.Reason, entry.Error = DecisionRefused, ref.Reason, ref.Detail
		if aerr := g.Audit.Write(entry); aerr != nil {
			return nil, errors.Join(err, aerr)
		}
		return nil, err
	}
	entry.Decision = DecisionAllowed
	if aerr := g.Audit.Write(entry); aerr != nil {
		return nil, fmt.Errorf("audit log unwritable, call not run: %w", aerr)
	}
	out, err := fn(ctx, role)
	entry.Time = now().UTC()
	entry.DurationMS = float64(entry.Time.Sub(start.UTC()).Microseconds()) / 1000
	switch {
	case errors.As(err, &ref):
		entry.Decision, entry.Reason, entry.Error = DecisionRefused, ref.Reason, ref.Detail
	case err != nil:
		entry.Decision, entry.Result, entry.Error = DecisionDone, "error", err.Error()
	default:
		entry.Decision, entry.Result = DecisionDone, "ok"
	}
	if aerr := g.Audit.Write(entry); aerr != nil {
		return out, errors.Join(err, aerr)
	}
	return out, err
}

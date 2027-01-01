package guard

import (
	"encoding/json"
	"io"
	"sync"
	"time"
)

// MaxAuditArgsBytes caps the arguments stored per entry.
const MaxAuditArgsBytes = 2048

// AuditEntry is one line of the audit log (design.md section 9). It never
// holds the caller's token.
type AuditEntry struct {
	Time       time.Time `json:"time"`
	Server     string    `json:"server"`
	IncidentID string    `json:"incident_id,omitempty"`
	Role       string    `json:"role,omitempty"`
	Tool       string    `json:"tool"`
	Args       string    `json:"args"`
	Decision   string    `json:"decision"` // refused, allowed (before the tool runs) or done (after)
	Reason     string    `json:"reason,omitempty"`
	Result     string    `json:"result,omitempty"` // ok or error, on done lines
	Error      string    `json:"error,omitempty"`
	DurationMS float64   `json:"duration_ms"`
}

// AuditLog appends JSON lines to a writer (an O_APPEND file on the server's
// volume in the cluster). One Write call per line keeps lines whole.
type AuditLog struct {
	mu sync.Mutex
	w  io.Writer
}

// NewAuditLog writes to w.
func NewAuditLog(w io.Writer) *AuditLog { return &AuditLog{w: w} }

// Write appends one entry.
func (a *AuditLog) Write(e AuditEntry) error {
	line, err := json.Marshal(e)
	if err != nil {
		return err
	}
	line = append(line, '\n')
	a.mu.Lock()
	defer a.mu.Unlock()
	_, err = a.w.Write(line)
	return err
}

// auditArgs renders arguments as JSON, cut to MaxAuditArgsBytes.
func auditArgs(args any) string {
	b, err := json.Marshal(args)
	if err != nil {
		return `"<unencodable>"`
	}
	if len(b) > MaxAuditArgsBytes {
		return string(b[:MaxAuditArgsBytes]) + "...<truncated>"
	}
	return string(b)
}

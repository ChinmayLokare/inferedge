// Package guard holds the permission checks shared by the Go MCP servers
// (design.md 8.8 and section 9): which role may call which tool, token
// lookup by hash, the kill switch and the audit log. It has no MCP or agent
// framework imports, so the checks are plain code with table tests.
package guard

import (
	"fmt"
	"os"

	"go.yaml.in/yaml/v3"
)

// Policy is one server's slice of mcp/permissions.yaml.
type Policy struct {
	Server string
	roles  map[string]map[string]bool
	writes map[string]bool
}

type permissionsFile struct {
	Servers map[string]struct {
		Roles  map[string][]string `yaml:"roles"`
		Writes []string            `yaml:"writes"`
	} `yaml:"servers"`
}

// LoadPolicy reads the permission table for one server.
func LoadPolicy(path, server string) (*Policy, error) {
	data, err := os.ReadFile(path)
	if err != nil {
		return nil, err
	}
	return ParsePolicy(data, server)
}

// ParsePolicy parses permissions.yaml content for one server. A write tool
// that no role may call is a config error, so typos can't hide a tool.
func ParsePolicy(data []byte, server string) (*Policy, error) {
	var f permissionsFile
	if err := yaml.Unmarshal(data, &f); err != nil {
		return nil, fmt.Errorf("permissions: %w", err)
	}
	s, ok := f.Servers[server]
	if !ok {
		return nil, fmt.Errorf("permissions: no entry for server %q", server)
	}
	p := &Policy{Server: server, roles: map[string]map[string]bool{}, writes: map[string]bool{}}
	known := map[string]bool{}
	for role, tools := range s.Roles {
		p.roles[role] = map[string]bool{}
		for _, t := range tools {
			p.roles[role][t] = true
			known[t] = true
		}
	}
	for _, t := range s.Writes {
		if !known[t] {
			return nil, fmt.Errorf("permissions: write tool %q on %s is not granted to any role", t, server)
		}
		p.writes[t] = true
	}
	return p, nil
}

// Allowed reports whether role may call tool.
func (p *Policy) Allowed(role, tool string) bool { return p.roles[role][tool] }

// IsWrite reports whether tool changes something (and so obeys the kill switch).
func (p *Policy) IsWrite(tool string) bool { return p.writes[tool] }

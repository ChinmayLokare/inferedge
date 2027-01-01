package guard

import (
	"crypto/sha256"
	"encoding/hex"
	"fmt"
	"os"
	"strings"

	"go.yaml.in/yaml/v3"
)

// Tokens maps the SHA-256 of each role token to its role. Only hashes are
// held in memory and on disk; the tokens themselves stay with the callers.
type Tokens struct {
	byHash map[[sha256.Size]byte]string
}

// HashToken returns the hex SHA-256 of a token, the form stored in Secrets.
func HashToken(token string) string {
	sum := sha256.Sum256([]byte(token))
	return hex.EncodeToString(sum[:])
}

// LoadTokens reads a YAML map of hex SHA-256 hash to role (mounted from a
// Kubernetes Secret).
func LoadTokens(path string) (*Tokens, error) {
	data, err := os.ReadFile(path)
	if err != nil {
		return nil, err
	}
	return ParseTokens(data)
}

// ParseTokens parses the hash-to-role map and rejects malformed hashes.
func ParseTokens(data []byte) (*Tokens, error) {
	var raw map[string]string
	if err := yaml.Unmarshal(data, &raw); err != nil {
		return nil, fmt.Errorf("tokens: %w", err)
	}
	t := &Tokens{byHash: map[[sha256.Size]byte]string{}}
	for h, role := range raw {
		b, err := hex.DecodeString(strings.ToLower(h))
		if err != nil || len(b) != sha256.Size {
			return nil, fmt.Errorf("tokens: %q is not a hex SHA-256", h)
		}
		if role == "" {
			return nil, fmt.Errorf("tokens: empty role for hash %s", h)
		}
		t.byHash[[sha256.Size]byte(b)] = role
	}
	return t, nil
}

// Role returns the role for a presented token. The lookup is on the hash, so
// the time taken doesn't depend on how much of a real token was guessed.
func (t *Tokens) Role(token string) (string, bool) {
	if token == "" {
		return "", false
	}
	role, ok := t.byHash[sha256.Sum256([]byte(token))]
	return role, ok
}

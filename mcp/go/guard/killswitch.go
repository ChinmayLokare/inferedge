package guard

import (
	"context"
	"crypto/tls"
	"crypto/x509"
	"encoding/json"
	"fmt"
	"net/http"
	"os"
	"strings"
	"time"
)

// KillSwitch says whether write tools may run. Any error means "no":
// the guard fails closed (design.md section 9).
type KillSwitch interface {
	WritesEnabled(ctx context.Context) (bool, error)
}

// StaticKillSwitch is a fixed answer, for tests and local stdio use.
type StaticKillSwitch struct {
	Enabled bool
	Err     error
}

// WritesEnabled returns the fixed answer.
func (s StaticKillSwitch) WritesEnabled(context.Context) (bool, error) { return s.Enabled, s.Err }

// ConfigMapKillSwitch reads a ConfigMap through the Kubernetes API on every
// call, so flipping it takes effect at once (a mounted volume can lag a
// minute). Writes are enabled only if data.writes_enabled is exactly "true".
type ConfigMapKillSwitch struct {
	BaseURL   string // https://kubernetes.default.svc
	Namespace string
	Name      string
	TokenPath string // ServiceAccount token file, re-read each call (it rotates)
	Client    *http.Client
}

const saDir = "/var/run/secrets/kubernetes.io/serviceaccount"

// NewInClusterKillSwitch builds a ConfigMapKillSwitch from the pod's
// ServiceAccount files.
func NewInClusterKillSwitch(namespace, name string) (*ConfigMapKillSwitch, error) {
	ca, err := os.ReadFile(saDir + "/ca.crt")
	if err != nil {
		return nil, err
	}
	pool := x509.NewCertPool()
	if !pool.AppendCertsFromPEM(ca) {
		return nil, fmt.Errorf("kill switch: no CA certificates in %s/ca.crt", saDir)
	}
	return &ConfigMapKillSwitch{
		BaseURL:   "https://kubernetes.default.svc",
		Namespace: namespace,
		Name:      name,
		TokenPath: saDir + "/token",
		Client: &http.Client{
			Timeout:   2 * time.Second,
			Transport: &http.Transport{TLSClientConfig: &tls.Config{RootCAs: pool, MinVersion: tls.VersionTLS12}},
		},
	}, nil
}

// WritesEnabled fetches the ConfigMap. A missing ConfigMap, a missing key or
// any other value than "true" disables writes.
func (k *ConfigMapKillSwitch) WritesEnabled(ctx context.Context) (bool, error) {
	token, err := os.ReadFile(k.TokenPath)
	if err != nil {
		return false, fmt.Errorf("kill switch: %w", err)
	}
	url := fmt.Sprintf("%s/api/v1/namespaces/%s/configmaps/%s", k.BaseURL, k.Namespace, k.Name)
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, url, nil)
	if err != nil {
		return false, err
	}
	req.Header.Set("Authorization", "Bearer "+strings.TrimSpace(string(token)))
	resp, err := k.Client.Do(req)
	if err != nil {
		return false, fmt.Errorf("kill switch: %w", err)
	}
	defer func() { _ = resp.Body.Close() }()
	if resp.StatusCode != http.StatusOK {
		return false, fmt.Errorf("kill switch: ConfigMap %s/%s returned %d", k.Namespace, k.Name, resp.StatusCode)
	}
	var cm struct {
		Data map[string]string `json:"data"`
	}
	if err := json.NewDecoder(resp.Body).Decode(&cm); err != nil {
		return false, fmt.Errorf("kill switch: %w", err)
	}
	return cm.Data["writes_enabled"] == "true", nil
}

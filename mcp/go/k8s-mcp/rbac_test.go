package main

import (
	"os"
	"path/filepath"
	"slices"
	"sort"
	"testing"

	"go.yaml.in/yaml/v3"
)

// TestRBACMatchesLimits keeps the chart's RBAC (charts/mcp/values.yaml) and
// the server's own limits (limits.yaml) in step: the two locks must guard the
// same door. A change to one without the other fails here.
func TestRBACMatchesLimits(t *testing.T) {
	raw, err := os.ReadFile(filepath.Join("..", "..", "..", "charts", "mcp", "values.yaml"))
	if err != nil {
		t.Fatal(err)
	}
	var v struct {
		RBAC struct {
			ReadNamespaces     []string `yaml:"readNamespaces"`
			WriteNamespace     string   `yaml:"writeNamespace"`
			ConfigMap          string   `yaml:"configMap"`
			RestartDeployments []string `yaml:"restartDeployments"`
			ScaleDeployment    string   `yaml:"scaleDeployment"`
		} `yaml:"rbac"`
	}
	if err := yaml.Unmarshal(raw, &v); err != nil {
		t.Fatal(err)
	}
	l, err := parseLimits(defaultLimits)
	if err != nil {
		t.Fatal(err)
	}
	r := v.RBAC
	if !slices.Equal(sorted(r.ReadNamespaces), sorted(l.ReadNamespaces)) {
		t.Errorf("read namespaces: RBAC %v, limits %v", r.ReadNamespaces, l.ReadNamespaces)
	}
	if r.WriteNamespace != l.WriteNamespace || r.WriteNamespace == productionNamespace {
		t.Errorf("write namespace: RBAC %q, limits %q", r.WriteNamespace, l.WriteNamespace)
	}
	if r.ConfigMap != l.Config.ConfigMap {
		t.Errorf("configmap: RBAC %q, limits %q", r.ConfigMap, l.Config.ConfigMap)
	}
	var restarts []string
	for _, k := range l.Config.Keys {
		for _, d := range k.Restarts {
			if !slices.Contains(restarts, d) {
				restarts = append(restarts, d)
			}
		}
	}
	if !slices.Equal(sorted(r.RestartDeployments), sorted(restarts)) {
		t.Errorf("restart deployments: RBAC %v, limits %v", r.RestartDeployments, restarts)
	}
	if !slices.Contains(r.RestartDeployments, l.Memory.Deployment) {
		t.Errorf("memory deployment %q can't be patched under RBAC %v", l.Memory.Deployment, r.RestartDeployments)
	}
	if r.ScaleDeployment != l.Scale.Deployment {
		t.Errorf("scale deployment: RBAC %q, limits %q", r.ScaleDeployment, l.Scale.Deployment)
	}
}

func sorted(s []string) []string {
	c := slices.Clone(s)
	sort.Strings(c)
	return c
}

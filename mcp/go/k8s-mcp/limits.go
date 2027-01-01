package main

import (
	_ "embed"
	"fmt"
	"strconv"

	"go.yaml.in/yaml/v3"
)

//go:embed limits.yaml
var defaultLimits []byte

type keySpec struct {
	Type     string   `yaml:"type"` // int or enum
	Min      int      `yaml:"min"`
	Max      int      `yaml:"max"`
	Values   []string `yaml:"values"`
	Restarts []string `yaml:"restarts"`
}

// Limits is limits.yaml.
type Limits struct {
	ReadNamespaces []string `yaml:"read_namespaces"`
	WriteNamespace string   `yaml:"write_namespace"`
	Kinds          []string `yaml:"kinds"`
	Logs           struct {
		MaxMinutes int `yaml:"max_minutes"`
		MaxLines   int `yaml:"max_lines"`
	} `yaml:"logs"`
	Config struct {
		ConfigMap string             `yaml:"configmap"`
		Keys      map[string]keySpec `yaml:"keys"`
	} `yaml:"config"`
	Scale struct {
		Deployment string `yaml:"deployment"`
		Min        int    `yaml:"min"`
		Max        int    `yaml:"max"`
	} `yaml:"scale"`
	Memory struct {
		Deployment string `yaml:"deployment"`
		Container  string `yaml:"container"`
		MinMiB     int    `yaml:"min_mib"`
		MaxMiB     int    `yaml:"max_mib"`
	} `yaml:"memory"`
}

// parseLimits loads limits.yaml and rejects settings that would widen the
// boundary by accident: the write namespace must be one of the read
// namespaces and must not be the production namespace.
func parseLimits(data []byte) (*Limits, error) {
	var l Limits
	if err := yaml.Unmarshal(data, &l); err != nil {
		return nil, fmt.Errorf("limits: %w", err)
	}
	if l.WriteNamespace == "" || l.WriteNamespace == productionNamespace {
		return nil, fmt.Errorf("limits: write_namespace must be set and must not be %q", productionNamespace)
	}
	if !contains(l.ReadNamespaces, l.WriteNamespace) {
		return nil, fmt.Errorf("limits: write_namespace %q is not in read_namespaces", l.WriteNamespace)
	}
	if contains(l.Kinds, "secret") {
		return nil, fmt.Errorf("limits: secrets are never readable")
	}
	for _, k := range l.Kinds {
		if _, err := kindPath(k, "x"); err != nil {
			return nil, fmt.Errorf("limits: %w", err)
		}
	}
	if l.Logs.MaxMinutes < 1 || l.Logs.MaxLines < 1 {
		return nil, fmt.Errorf("limits: logs limits must be positive")
	}
	if l.Config.ConfigMap == "" || l.Scale.Deployment == "" || l.Scale.Min < 0 || l.Scale.Max < l.Scale.Min {
		return nil, fmt.Errorf("limits: config.configmap, scale.deployment and a scale range are required")
	}
	if l.Memory.Deployment == "" || l.Memory.Container == "" || l.Memory.MinMiB < 64 || l.Memory.MaxMiB < l.Memory.MinMiB {
		return nil, fmt.Errorf("limits: memory needs a deployment, a container and a range of at least 64 MiB")
	}
	for key, spec := range l.Config.Keys {
		switch spec.Type {
		case "int":
			if spec.Max < spec.Min {
				return nil, fmt.Errorf("limits: %s: max < min", key)
			}
		case "enum":
			if len(spec.Values) == 0 {
				return nil, fmt.Errorf("limits: %s: enum needs values", key)
			}
		default:
			return nil, fmt.Errorf("limits: %s: type must be int or enum", key)
		}
		if len(spec.Restarts) == 0 {
			return nil, fmt.Errorf("limits: %s: restarts must name the Deployments that read it", key)
		}
	}
	return &l, nil
}

// productionNamespace can never be the write namespace.
const productionNamespace = "inferedge"

// checkValue validates a config value against its key's spec.
func (s keySpec) checkValue(v string) error {
	if s.Type == "enum" {
		if !contains(s.Values, v) {
			return fmt.Errorf("%q is not one of %v", v, s.Values)
		}
		return nil
	}
	n, err := strconv.Atoi(v)
	if err != nil || strconv.Itoa(n) != v {
		return fmt.Errorf("%q is not a plain integer", v)
	}
	if n < s.Min || n > s.Max {
		return fmt.Errorf("%d is outside %d to %d", n, s.Min, s.Max)
	}
	return nil
}

func contains(list []string, v string) bool {
	for _, x := range list {
		if x == v {
			return true
		}
	}
	return false
}

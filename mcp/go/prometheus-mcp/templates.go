package main

import (
	_ "embed"
	"fmt"
	"regexp"
	"sort"
	"strings"

	"github.com/ChinmayLokare/inferedge/mcp/guard"
	"go.yaml.in/yaml/v3"
)

//go:embed templates.yaml
var defaultTemplates []byte

// Refusal reasons for query arguments (audited by the guard).
const (
	ReasonUnknownTemplate = "unknown_template"
	ReasonBadParam        = "bad_param"
	ReasonRangeTooLong    = "range_too_long"
	ReasonTooManyPoints   = "too_many_points"
	ReasonTooManySeries   = "too_many_series"
)

type paramSpec struct {
	Enum    []string `yaml:"enum"`
	Pattern string   `yaml:"pattern"`
	re      *regexp.Regexp
}

// Template is one allowed query.
type Template struct {
	Name        string               `yaml:"name"`
	Description string               `yaml:"description"`
	Causes      []string             `yaml:"causes"`
	Unit        string               `yaml:"unit"`
	Query       string               `yaml:"query"`
	Params      map[string]paramSpec `yaml:"params"`
}

var placeholder = regexp.MustCompile(`\{\{([a-z_]+)\}\}`)

// parseTemplates loads and checks the template file: every placeholder has a
// param, every param is used and has an enum or a pattern.
func parseTemplates(data []byte) (map[string]*Template, error) {
	var f struct {
		Templates []*Template `yaml:"templates"`
	}
	if err := yaml.Unmarshal(data, &f); err != nil {
		return nil, fmt.Errorf("templates: %w", err)
	}
	out := map[string]*Template{}
	for _, t := range f.Templates {
		if t.Name == "" || t.Query == "" {
			return nil, fmt.Errorf("templates: a template needs a name and a query")
		}
		if _, dup := out[t.Name]; dup {
			return nil, fmt.Errorf("templates: %s defined twice", t.Name)
		}
		used := map[string]bool{}
		for _, m := range placeholder.FindAllStringSubmatch(t.Query, -1) {
			used[m[1]] = true
			if _, ok := t.Params[m[1]]; !ok {
				return nil, fmt.Errorf("templates: %s uses {{%s}} but declares no such param", t.Name, m[1])
			}
		}
		for name, p := range t.Params {
			if !used[name] {
				return nil, fmt.Errorf("templates: %s declares param %s but doesn't use it", t.Name, name)
			}
			if len(p.Enum) == 0 && p.Pattern == "" {
				return nil, fmt.Errorf("templates: %s param %s needs an enum or a pattern", t.Name, name)
			}
			if p.Pattern != "" {
				re, err := regexp.Compile("^(?:" + p.Pattern + ")$")
				if err != nil {
					return nil, fmt.Errorf("templates: %s param %s: %w", t.Name, name, err)
				}
				p.re = re
				t.Params[name] = p
			}
		}
		out[t.Name] = t
	}
	return out, nil
}

// render fills a template. Values must be in the enum or match the pattern
// in full; unknown and missing params are refused.
func render(t *Template, params map[string]string) (string, error) {
	for name := range params {
		if _, ok := t.Params[name]; !ok {
			return "", guard.Refuse(ReasonBadParam, fmt.Sprintf("%s has no param %q", t.Name, name))
		}
	}
	values := map[string]string{}
	for name, spec := range t.Params {
		v, ok := params[name]
		if !ok {
			return "", guard.Refuse(ReasonBadParam, fmt.Sprintf("%s needs param %q", t.Name, name))
		}
		if !allowed(spec, v) {
			return "", guard.Refuse(ReasonBadParam, fmt.Sprintf("%s: %s=%q is not allowed (%s)", t.Name, name, v, describe(spec)))
		}
		values[name] = v
	}
	return placeholder.ReplaceAllStringFunc(t.Query, func(m string) string {
		return values[placeholder.FindStringSubmatch(m)[1]]
	}), nil
}

func allowed(spec paramSpec, v string) bool {
	for _, e := range spec.Enum {
		if v == e {
			return true
		}
	}
	return spec.re != nil && spec.re.MatchString(v)
}

func describe(spec paramSpec) string {
	if len(spec.Enum) > 0 {
		return "one of " + strings.Join(spec.Enum, ", ")
	}
	return "must match " + spec.Pattern
}

// TemplateInfo is what list_templates returns.
type TemplateInfo struct {
	Name        string              `json:"name"`
	Description string              `json:"description"`
	Causes      []string            `json:"causes"`
	Unit        string              `json:"unit"`
	Params      map[string][]string `json:"params" jsonschema:"allowed values per param; a pattern is shown as one entry starting with ~"`
}

func listTemplates(ts map[string]*Template) []TemplateInfo {
	names := make([]string, 0, len(ts))
	for n := range ts {
		names = append(names, n)
	}
	sort.Strings(names)
	out := make([]TemplateInfo, 0, len(names))
	for _, n := range names {
		t := ts[n]
		params := map[string][]string{}
		for p, spec := range t.Params {
			if len(spec.Enum) > 0 {
				params[p] = spec.Enum
			} else {
				params[p] = []string{"~" + spec.Pattern}
			}
		}
		out = append(out, TemplateInfo{Name: t.Name, Description: t.Description, Causes: t.Causes, Unit: t.Unit, Params: params})
	}
	return out
}

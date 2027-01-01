package main

import (
	"sort"
	"strconv"
	"strings"
	"time"
)

// Minimal views of API objects: only the fields the summaries use.

type objectMeta struct {
	Name              string            `json:"name"`
	CreationTimestamp time.Time         `json:"creationTimestamp"`
	Labels            map[string]string `json:"labels"`
	Annotations       map[string]string `json:"annotations"`
	OwnerReferences   []struct {
		Kind string `json:"kind"`
		Name string `json:"name"`
	} `json:"ownerReferences"`
}

type envVar struct {
	Name      string `json:"name"`
	Value     string `json:"value"`
	ValueFrom any    `json:"valueFrom"`
}

type container struct {
	Name      string   `json:"name"`
	Image     string   `json:"image"`
	Env       []envVar `json:"env"`
	Resources any      `json:"resources"`
}

type podTemplate struct {
	Metadata objectMeta `json:"metadata"`
	Spec     struct {
		Containers []container `json:"containers"`
	} `json:"spec"`
}

type workload struct { // Deployment, Rollout, ReplicaSet
	Metadata objectMeta `json:"metadata"`
	Spec     struct {
		Replicas *int        `json:"replicas"`
		Template podTemplate `json:"template"`
	} `json:"spec"`
	Status struct {
		Replicas          int    `json:"replicas"`
		ReadyReplicas     int    `json:"readyReplicas"`
		UpdatedReplicas   int    `json:"updatedReplicas"`
		AvailableReplicas int    `json:"availableReplicas"`
		Phase             string `json:"phase"` // Rollout only
		Conditions        []struct {
			Type    string `json:"type"`
			Status  string `json:"status"`
			Reason  string `json:"reason"`
			Message string `json:"message"`
		} `json:"conditions"`
	} `json:"status"`
}

type containerState struct {
	Waiting *struct {
		Reason string `json:"reason"`
	} `json:"waiting"`
	Running *struct {
		StartedAt time.Time `json:"startedAt"`
	} `json:"running"`
	Terminated *struct {
		Reason     string    `json:"reason"`
		ExitCode   int       `json:"exitCode"`
		FinishedAt time.Time `json:"finishedAt"`
	} `json:"terminated"`
}

type pod struct {
	Metadata objectMeta `json:"metadata"`
	Spec     struct {
		NodeName   string      `json:"nodeName"`
		Containers []container `json:"containers"`
	} `json:"spec"`
	Status struct {
		Phase             string    `json:"phase"`
		StartTime         time.Time `json:"startTime"`
		ContainerStatuses []struct {
			Name         string         `json:"name"`
			Ready        bool           `json:"ready"`
			RestartCount int            `json:"restartCount"`
			State        containerState `json:"state"`
			LastState    containerState `json:"lastState"`
		} `json:"containerStatuses"`
	} `json:"status"`
}

type configMap struct {
	Metadata objectMeta        `json:"metadata"`
	Data     map[string]string `json:"data"`
}

type service struct {
	Metadata objectMeta `json:"metadata"`
	Spec     struct {
		Type      string `json:"type"`
		ClusterIP string `json:"clusterIP"`
		Ports     []struct {
			Name       string `json:"name"`
			Port       int    `json:"port"`
			TargetPort any    `json:"targetPort"`
		} `json:"ports"`
	} `json:"spec"`
}

// Summaries returned to callers. Strings that come from the cluster (labels,
// annotations, messages, env values) are cut to maxText.
const maxText = 256

func cut(s string) string {
	if len(s) > maxText {
		return s[:maxText] + "..."
	}
	return s
}

// ContainerInfo is a container's image, resources and literal env values
// (values from Secrets or ConfigMaps are named, never read).
type ContainerInfo struct {
	Name      string            `json:"name"`
	Image     string            `json:"image"`
	Resources any               `json:"resources,omitempty"`
	Env       map[string]string `json:"env,omitempty"`
}

func containers(cs []container) []ContainerInfo {
	out := []ContainerInfo{}
	for _, c := range cs {
		ci := ContainerInfo{Name: c.Name, Image: cut(c.Image), Resources: c.Resources}
		for _, e := range c.Env {
			if ci.Env == nil {
				ci.Env = map[string]string{}
			}
			if e.ValueFrom != nil {
				ci.Env[e.Name] = "(from a reference, not shown)"
			} else {
				ci.Env[e.Name] = cut(e.Value)
			}
		}
		out = append(out, ci)
	}
	return out
}

// relevantAnnotations keeps the annotations that explain changes.
func relevantAnnotations(a map[string]string) map[string]string {
	out := map[string]string{}
	keys := make([]string, 0, len(a))
	for k := range a {
		if strings.HasPrefix(k, "checksum/") || strings.HasPrefix(k, "inferedge.dev/") ||
			k == "deployment.kubernetes.io/revision" || k == "rollout.argoproj.io/revision" {
			keys = append(keys, k)
		}
	}
	sort.Strings(keys)
	for _, k := range keys {
		out[k] = cut(a[k])
	}
	return out
}

// WorkloadInfo summarizes a Deployment, Rollout or ReplicaSet.
type WorkloadInfo struct {
	Name        string            `json:"name"`
	Created     time.Time         `json:"created"`
	Replicas    *int              `json:"replicas"`
	Ready       int               `json:"ready"`
	Updated     int               `json:"updated"`
	Available   int               `json:"available"`
	Phase       string            `json:"phase,omitempty"`
	Owner       string            `json:"owner,omitempty"`
	Annotations map[string]string `json:"annotations,omitempty"`
	Template    map[string]string `json:"template_annotations,omitempty"`
	Containers  []ContainerInfo   `json:"containers"`
	Conditions  []string          `json:"conditions,omitempty"`
}

func summarizeWorkload(w workload) WorkloadInfo {
	info := WorkloadInfo{
		Name: w.Metadata.Name, Created: w.Metadata.CreationTimestamp.UTC(), Replicas: w.Spec.Replicas,
		Ready: w.Status.ReadyReplicas, Updated: w.Status.UpdatedReplicas, Available: w.Status.AvailableReplicas,
		Phase: w.Status.Phase, Annotations: relevantAnnotations(w.Metadata.Annotations),
		Template: relevantAnnotations(w.Spec.Template.Metadata.Annotations), Containers: containers(w.Spec.Template.Spec.Containers),
	}
	for _, o := range w.Metadata.OwnerReferences {
		info.Owner = o.Kind + "/" + o.Name
	}
	for _, c := range w.Status.Conditions {
		info.Conditions = append(info.Conditions, cut(c.Type+"="+c.Status+" "+c.Reason+": "+c.Message))
	}
	return info
}

// PodInfo summarizes a pod, including why containers last stopped
// (for example OOMKilled).
type PodInfo struct {
	Name       string              `json:"name"`
	Phase      string              `json:"phase"`
	Node       string              `json:"node"`
	Started    time.Time           `json:"started"`
	App        string              `json:"app,omitempty"`
	Containers []PodContainerState `json:"containers"`
}

// PodContainerState is one container's current and last state.
type PodContainerState struct {
	Name      string `json:"name"`
	Ready     bool   `json:"ready"`
	Restarts  int    `json:"restarts"`
	State     string `json:"state"`
	LastState string `json:"last_state,omitempty"`
}

func describeState(s containerState) string {
	switch {
	case s.Waiting != nil:
		return "waiting: " + cut(s.Waiting.Reason)
	case s.Running != nil:
		return "running since " + s.Running.StartedAt.UTC().Format(time.RFC3339)
	case s.Terminated != nil:
		return "terminated: " + cut(s.Terminated.Reason) + " (exit " + itoa(s.Terminated.ExitCode) + ") at " + s.Terminated.FinishedAt.UTC().Format(time.RFC3339)
	}
	return ""
}

func summarizePod(p pod) PodInfo {
	info := PodInfo{Name: p.Metadata.Name, Phase: p.Status.Phase, Node: p.Spec.NodeName, Started: p.Status.StartTime.UTC(), App: cut(p.Metadata.Labels["app"]), Containers: []PodContainerState{}}
	for _, c := range p.Status.ContainerStatuses {
		info.Containers = append(info.Containers, PodContainerState{Name: c.Name, Ready: c.Ready, Restarts: c.RestartCount, State: describeState(c.State), LastState: describeState(c.LastState)})
	}
	return info
}

// ConfigMapInfo holds a ConfigMap's data (the platform's ConfigMaps hold no
// secrets; Secrets are never readable).
type ConfigMapInfo struct {
	Name string            `json:"name"`
	Data map[string]string `json:"data"`
}

func summarizeConfigMap(c configMap) ConfigMapInfo {
	info := ConfigMapInfo{Name: c.Metadata.Name, Data: map[string]string{}}
	for k, v := range c.Data {
		info.Data[k] = cut(v)
	}
	return info
}

// ServiceInfo summarizes a Service.
type ServiceInfo struct {
	Name      string   `json:"name"`
	Type      string   `json:"type"`
	ClusterIP string   `json:"cluster_ip"`
	Ports     []string `json:"ports"`
}

func summarizeService(s service) ServiceInfo {
	info := ServiceInfo{Name: s.Metadata.Name, Type: s.Spec.Type, ClusterIP: s.Spec.ClusterIP, Ports: []string{}}
	for _, p := range s.Spec.Ports {
		info.Ports = append(info.Ports, cut(p.Name)+":"+itoa(p.Port))
	}
	return info
}

func itoa(n int) string { return strconv.Itoa(n) }

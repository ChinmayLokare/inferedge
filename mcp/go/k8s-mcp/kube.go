package main

import (
	"bytes"
	"context"
	"crypto/tls"
	"crypto/x509"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"os"
	"strings"
	"time"
)

// kube is the slice of the Kubernetes API k8s-mcp uses. Plain HTTP (no
// client-go): a handful of endpoints, a small binary, and tests can check
// every method and path the server sends.
type kube interface {
	get(ctx context.Context, path string, q url.Values, out any) error
	getText(ctx context.Context, path string, q url.Values, maxBytes int64) (string, error)
	patch(ctx context.Context, path, contentType string, body any) error
}

type restKube struct {
	base      string
	tokenPath string // re-read per request (ServiceAccount tokens rotate); "" = no auth (kubectl proxy)
	client    *http.Client
}

const saDir = "/var/run/secrets/kubernetes.io/serviceaccount"

// newKube uses the pod's ServiceAccount in a cluster, or KUBE_API_URL (for
// example `kubectl proxy`) outside one.
func newKube() (*restKube, error) {
	if u := os.Getenv("KUBE_API_URL"); u != "" {
		return &restKube{base: strings.TrimRight(u, "/"), client: &http.Client{Timeout: 10 * time.Second}}, nil
	}
	host, port := os.Getenv("KUBERNETES_SERVICE_HOST"), os.Getenv("KUBERNETES_SERVICE_PORT")
	if host == "" || port == "" {
		return nil, fmt.Errorf("not in a cluster and KUBE_API_URL is not set")
	}
	ca, err := os.ReadFile(saDir + "/ca.crt")
	if err != nil {
		return nil, err
	}
	pool := x509.NewCertPool()
	if !pool.AppendCertsFromPEM(ca) {
		return nil, fmt.Errorf("no CA certificates in %s/ca.crt", saDir)
	}
	return &restKube{
		base:      "https://" + host + ":" + port,
		tokenPath: saDir + "/token",
		client: &http.Client{Timeout: 10 * time.Second, Transport: &http.Transport{
			TLSClientConfig: &tls.Config{RootCAs: pool, MinVersion: tls.VersionTLS12},
		}},
	}, nil
}

// apiError is a non-2xx answer from the API server.
type apiError struct {
	Status  int
	Message string
}

func (e *apiError) Error() string { return fmt.Sprintf("kubernetes API %d: %s", e.Status, e.Message) }

func (k *restKube) do(ctx context.Context, method, path string, q url.Values, contentType string, body []byte, maxBytes int64) ([]byte, error) {
	u := k.base + path
	if len(q) > 0 {
		u += "?" + q.Encode()
	}
	req, err := http.NewRequestWithContext(ctx, method, u, bytes.NewReader(body))
	if err != nil {
		return nil, err
	}
	if contentType != "" {
		req.Header.Set("Content-Type", contentType)
	}
	if k.tokenPath != "" {
		token, err := os.ReadFile(k.tokenPath)
		if err != nil {
			return nil, err
		}
		req.Header.Set("Authorization", "Bearer "+strings.TrimSpace(string(token)))
	}
	resp, err := k.client.Do(req)
	if err != nil {
		return nil, err
	}
	defer func() { _ = resp.Body.Close() }()
	data, err := io.ReadAll(io.LimitReader(resp.Body, maxBytes))
	if err != nil {
		return nil, err
	}
	if resp.StatusCode/100 != 2 {
		var st struct {
			Message string `json:"message"`
		}
		_ = json.Unmarshal(data, &st)
		if st.Message == "" {
			st.Message = http.StatusText(resp.StatusCode)
		}
		return nil, &apiError{Status: resp.StatusCode, Message: st.Message}
	}
	return data, nil
}

func (k *restKube) get(ctx context.Context, path string, q url.Values, out any) error {
	data, err := k.do(ctx, http.MethodGet, path, q, "", nil, 16<<20)
	if err != nil {
		return err
	}
	return json.Unmarshal(data, out)
}

func (k *restKube) getText(ctx context.Context, path string, q url.Values, maxBytes int64) (string, error) {
	data, err := k.do(ctx, http.MethodGet, path, q, "", nil, maxBytes)
	return string(data), err
}

func (k *restKube) patch(ctx context.Context, path, contentType string, body any) error {
	b, err := json.Marshal(body)
	if err != nil {
		return err
	}
	_, err = k.do(ctx, http.MethodPatch, path, nil, contentType, b, 1<<20)
	return err
}

// API paths for the kinds k8s-mcp knows.
func kindPath(kind, namespace string) (string, error) {
	switch kind {
	case "deployment":
		return "/apis/apps/v1/namespaces/" + namespace + "/deployments", nil
	case "replicaset":
		return "/apis/apps/v1/namespaces/" + namespace + "/replicasets", nil
	case "pod":
		return "/api/v1/namespaces/" + namespace + "/pods", nil
	case "configmap":
		return "/api/v1/namespaces/" + namespace + "/configmaps", nil
	case "service":
		return "/api/v1/namespaces/" + namespace + "/services", nil
	case "rollout":
		return "/apis/argoproj.io/v1alpha1/namespaces/" + namespace + "/rollouts", nil
	}
	return "", fmt.Errorf("unknown kind %q", kind)
}

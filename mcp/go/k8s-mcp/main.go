// Command k8s-mcp is the Kubernetes MCP server (design.md 8.8): reads in
// inferedge and inferedge-staging, writes (patch_config, scale) only in
// staging, within limits.yaml. RBAC enforces the same boundary (M3 step 8).
//
// Environment: LISTEN_ADDR (default :8091), LIMITS_FILE (default: the
// embedded limits.yaml), KUBE_API_URL (outside a cluster, e.g. kubectl
// proxy), and the guard's PERMISSIONS_FILE, TOKENS_FILE, AUDIT_LOG,
// KILL_SWITCH (package mcpserve).
package main

import (
	"log"
	"net/http"
	"os"
	"time"

	"github.com/ChinmayLokare/inferedge/mcp/mcpserve"
)

func main() {
	g, err := mcpserve.GuardFromEnv("k8s-mcp")
	if err != nil {
		log.Fatal(err)
	}
	data := defaultLimits
	if path := os.Getenv("LIMITS_FILE"); path != "" {
		if data, err = os.ReadFile(path); err != nil {
			log.Fatal(err)
		}
	}
	limits, err := parseLimits(data)
	if err != nil {
		log.Fatal(err)
	}
	k, err := newKube()
	if err != nil {
		log.Fatal(err)
	}
	a := &app{limits: limits, kube: k, now: time.Now}
	addr := os.Getenv("LISTEN_ADDR")
	if addr == "" {
		addr = ":8091"
	}
	log.Printf("k8s-mcp: reads %v, writes %s, API %s, listening on %s", limits.ReadNamespaces, limits.WriteNamespace, k.base, addr)
	srv := &http.Server{Addr: addr, Handler: mcpserve.Handler(g, newServer(g, a)), ReadHeaderTimeout: 10 * time.Second}
	log.Fatal(srv.ListenAndServe())
}

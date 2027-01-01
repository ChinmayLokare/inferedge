// Command prometheus-mcp is the read-only metrics MCP server (design.md 8.8).
//
// Environment: PROMETHEUS_URL (default http://prometheus:9090), LISTEN_ADDR
// (default :8090), TEMPLATES_FILE (default: the embedded templates.yaml),
// and the guard's PERMISSIONS_FILE, TOKENS_FILE, AUDIT_LOG, KILL_SWITCH
// (package mcpserve).
package main

import (
	"log"
	"net/http"
	"os"
	"time"

	"github.com/ChinmayLokare/inferedge/mcp/mcpserve"
)

func main() {
	g, err := mcpserve.GuardFromEnv("prometheus-mcp")
	if err != nil {
		log.Fatal(err)
	}
	data := defaultTemplates
	if path := os.Getenv("TEMPLATES_FILE"); path != "" {
		if data, err = os.ReadFile(path); err != nil {
			log.Fatal(err)
		}
	}
	templates, err := parseTemplates(data)
	if err != nil {
		log.Fatal(err)
	}
	base := os.Getenv("PROMETHEUS_URL")
	if base == "" {
		base = "http://prometheus:9090"
	}
	a := &app{templates: templates, prom: &promClient{base: base, client: &http.Client{Timeout: 10 * time.Second}}, now: time.Now}
	addr := os.Getenv("LISTEN_ADDR")
	if addr == "" {
		addr = ":8090"
	}
	log.Printf("prometheus-mcp: %d templates, Prometheus %s, listening on %s", len(templates), base, addr)
	srv := &http.Server{Addr: addr, Handler: mcpserve.Handler(g, newServer(g, a)), ReadHeaderTimeout: 10 * time.Second}
	log.Fatal(srv.ListenAndServe())
}

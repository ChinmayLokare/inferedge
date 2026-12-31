{{- define "inferedge.prometheusConfig" -}}
global:
  scrape_interval: 5s
rule_files:
  - /etc/prometheus/rules/slo.yml
scrape_configs:
  - job_name: inferedge-gateway
    static_configs: [{targets: ["gateway:8080"]}]
  # Every worker pod, through the headless service (a static target on
  # the normal Service would scrape one random pod each time).
  - job_name: inferedge-worker
    dns_sd_configs:
      - names: ["worker-headless.{{ .Release.Namespace }}.svc.cluster.local"]
        type: A
        port: 8000
        refresh_interval: 5s
{{- end }}

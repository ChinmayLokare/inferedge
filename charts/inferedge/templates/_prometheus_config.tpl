{{- define "inferedge.prometheusConfig" -}}
global:
  scrape_interval: 5s
rule_files:
  - /etc/prometheus/rules/slo.yml
scrape_configs:
  - job_name: inferedge-gateway
    static_configs: [{targets: ["gateway:8080"]}]
  # Every worker pod, found through the Kubernetes API (read-only RBAC in
  # prometheus.yaml). Pod labels come along, so canary pods can be told
  # apart by rollouts_pod_template_hash (M2 step 10).
  - job_name: inferedge-worker
    kubernetes_sd_configs:
      - role: pod
        namespaces: {names: ["{{ .Release.Namespace }}"]}
    relabel_configs:
      - {source_labels: [__meta_kubernetes_pod_label_app], regex: worker, action: keep}
      - {source_labels: [__meta_kubernetes_pod_container_port_number], regex: "8000", action: keep}
      - {source_labels: [__meta_kubernetes_pod_name], target_label: pod}
      - {source_labels: [__meta_kubernetes_pod_label_rollouts_pod_template_hash], target_label: rollouts_pod_template_hash}
{{- end }}

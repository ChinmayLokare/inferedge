{{/* Egress rules shared by the MCP NetworkPolicies (networkpolicy.yaml). */}}
{{- define "mcp.egress.dns" }}
    - to:
        - namespaceSelector: {matchLabels: {kubernetes.io/metadata.name: kube-system}}
          podSelector: {matchLabels: {k8s-app: kube-dns}}
      ports: [{port: 53, protocol: UDP}, {port: 53, protocol: TCP}]
{{- end }}
{{- define "mcp.egress.apiserver" }}
    - to:
        - ipBlock:
            cidr: 0.0.0.0/0
            except: [{{ .podCIDR }}, {{ .serviceCIDR }}]
      ports:
        {{- range .apiServerPorts }}
        - {port: {{ . }}, protocol: TCP}
        {{- end }}
{{- end }}

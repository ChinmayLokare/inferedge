{{/*
One MCP server: ServiceAccount, audit-log volume, Deployment, Service.
Call with (dict "root" $ "name" "..." "image" "..." "port" N "command" list
"env" list "kube" bool "res" dict).
*/}}
{{- define "mcp.server" -}}
{{- $r := .root -}}
apiVersion: v1
kind: ServiceAccount
metadata:
  name: {{ .name }}
automountServiceAccountToken: false
---
# Append-only audit log (design.md 9); on its own volume so it outlives pods.
apiVersion: v1
kind: PersistentVolumeClaim
metadata:
  name: {{ .name }}-audit
spec:
  accessModes: [ReadWriteOnce]
  resources: {requests: {storage: {{ $r.Values.auditVolumeSize }}}}
---
apiVersion: apps/v1
kind: Deployment
metadata:
  name: {{ .name }}
  labels: {app: {{ .name }}, part-of: inferedge-mcp}
spec:
  replicas: 1
  strategy: {type: Recreate}      # the audit volume is ReadWriteOnce
  selector:
    matchLabels: {app: {{ .name }}}
  template:
    metadata:
      labels: {app: {{ .name }}, part-of: inferedge-mcp}
    spec:
      serviceAccountName: {{ .name }}
      # Only servers that have write tools get a Kubernetes token (to read the
      # kill switch; k8s-mcp also for its tools). What it may do is RBAC's job.
      automountServiceAccountToken: {{ .kube }}
      securityContext: {runAsNonRoot: true, runAsUser: 65532, runAsGroup: 65532, fsGroup: 65532, seccompProfile: {type: RuntimeDefault}}
      containers:
        - name: {{ .name }}
          image: {{ .image }}
          imagePullPolicy: IfNotPresent
          {{- with .command }}
          command: {{ toJson . }}
          {{- end }}
          ports: [{containerPort: {{ .port }}}]
          env:
            - {name: TOKENS_FILE, value: /etc/mcp/tokens/mcp_tokens.yaml}
            - {name: AUDIT_LOG, value: /var/log/mcp/audit.jsonl}
            {{- with .env }}
            {{- toYaml . | nindent 12 }}
            {{- end }}
          volumeMounts:
            - {name: tokens, mountPath: /etc/mcp/tokens, readOnly: true}
            - {name: audit, mountPath: /var/log/mcp}
          readinessProbe: {httpGet: {path: /healthz, port: {{ .port }}}, initialDelaySeconds: 2, periodSeconds: 5}
          livenessProbe: {httpGet: {path: /healthz, port: {{ .port }}}, initialDelaySeconds: 10, periodSeconds: 20}
          securityContext: {allowPrivilegeEscalation: false, readOnlyRootFilesystem: true, capabilities: {drop: [ALL]}}
          resources: {{- toYaml .res | nindent 12 }}
      volumes:
        - name: tokens
          secret: {secretName: {{ $r.Values.tokensSecret }}}
        - name: audit
          persistentVolumeClaim: {claimName: {{ .name }}-audit}
---
apiVersion: v1
kind: Service
metadata:
  name: {{ .name }}
  labels: {app: {{ .name }}}
spec:
  selector: {app: {{ .name }}}
  ports: [{port: {{ .port }}, targetPort: {{ .port }}}]
{{- end -}}

{{- define "agent.name" -}}
{{- .Release.Name | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{- define "agent.serviceAccount" -}}
{{- default (include "agent.name" .) .Values.serviceAccount.name -}}
{{- end -}}

{{- define "agent.labels" -}}
app.kubernetes.io/name: einfachllm-agent
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/component: agent
{{- end -}}

{{- define "agent.selector" -}}
app.kubernetes.io/name: einfachllm-agent
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end -}}

{{/* Environment shared by the A2A Deployment and the scheduled CronJob. */}}
{{- define "agent.env" -}}
- name: AGENT_MODULE
  value: {{ required "agent.module is required, e.g. agents.helm_agent" .Values.agent.module | quote }}
- name: AGENT_NAMESPACES
  value: {{ join "," .Values.agent.namespaces | quote }}
- name: EINFACHLLM_URL
  value: {{ .Values.gateway.url | quote }}
- name: EINFACHLLM_MODEL
  value: {{ .Values.gateway.model | quote }}
{{- if .Values.gateway.apiKeySecret.name }}
- name: EINFACHLLM_API_KEY
  valueFrom:
    secretKeyRef:
      name: {{ .Values.gateway.apiKeySecret.name }}
      key: {{ .Values.gateway.apiKeySecret.key }}
{{- else }}
- name: EINFACHLLM_TOKEN_FILE
  value: /var/run/secrets/einfachllm/token
{{- end }}
{{- with .Values.agent.extraEnv }}
{{ toYaml . }}
{{- end }}
{{- end -}}

{{/* Pod spec parts shared by the Deployment and the CronJob. */}}
{{- define "agent.podSecurity" -}}
serviceAccountName: {{ include "agent.serviceAccount" . }}
automountServiceAccountToken: false
securityContext:
  runAsNonRoot: true
  seccompProfile: { type: RuntimeDefault }
{{- end -}}

{{- define "agent.containerSecurity" -}}
securityContext:
  allowPrivilegeEscalation: false
  readOnlyRootFilesystem: true
  capabilities: { drop: [ALL] }
{{- end -}}

{{- define "agent.volumeMounts" -}}
- { name: tmp, mountPath: /tmp }
{{- if not .Values.gateway.apiKeySecret.name }}
- { name: gateway-token, mountPath: /var/run/secrets/einfachllm, readOnly: true }
{{- end }}
{{- end -}}

{{- define "agent.volumes" -}}
- name: tmp
  emptyDir: {}
{{- if not .Values.gateway.apiKeySecret.name }}
- name: gateway-token
  projected:
    sources:
      - serviceAccountToken:
          audience: {{ .Values.gateway.workloadAudience | quote }}
          expirationSeconds: {{ .Values.gateway.tokenExpirationSeconds }}
          path: token
{{- end }}
{{- end -}}

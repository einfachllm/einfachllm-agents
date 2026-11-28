{{- define "agent.name" -}}
{{- default .Release.Name .Values.nameOverride | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{/* Values a parent chart (deploy/) may set once for every agent. */}}
{{- define "agent.gatewayUrl" -}}
{{- (.Values.global).gatewayUrl | default .Values.gateway.url -}}
{{- end -}}
{{- define "agent.gatewayNamespace" -}}
{{- (.Values.global).gatewayNamespace | default .Values.gateway.namespace -}}
{{- end -}}
{{- define "agent.model" -}}
{{- (.Values.global).model | default .Values.gateway.model -}}
{{- end -}}
{{- define "agent.idp" -}}
{{- toYaml (merge (dict) ((.Values.global).idp | default dict) .Values.networkPolicy.egress.idp) -}}
{{- end -}}
{{- define "agent.image" -}}
{{- $g := (.Values.global).image | default dict -}}
{{- printf "%s:%s" ($g.agent | default .Values.image.repository) ($g.tag | default .Values.image.tag) -}}
{{- end -}}

{{- define "agent.serviceAccount" -}}
{{- default (include "agent.name" .) .Values.serviceAccount.name -}}
{{- end -}}

{{- define "agent.labels" -}}
app.kubernetes.io/name: einfachllm-agent
app.kubernetes.io/instance: {{ include "agent.name" . }}
app.kubernetes.io/component: agent
{{- end -}}

{{- define "agent.selector" -}}
app.kubernetes.io/name: einfachllm-agent
app.kubernetes.io/instance: {{ include "agent.name" . }}
{{- end -}}

{{/* Environment shared by the A2A Deployment and the scheduled CronJob. */}}
{{- define "agent.env" -}}
- name: AGENT_MODULE
  value: {{ required "agent.module is required, e.g. agents.helm_agent" .Values.agent.module | quote }}
- name: AGENT_NAMESPACES
  value: {{ join "," (.Values.agent.namespaces | default (.Values.global).namespaces | default list) | quote }}
- name: EINFACHLLM_URL
  value: {{ include "agent.gatewayUrl" . | quote }}
- name: EINFACHLLM_MODEL
  value: {{ include "agent.model" . | quote }}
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
{{- if ne (toString .Values.delegation.mode) "off" }}
- name: AGENT_DELEGATION
  value: {{ .Values.delegation.mode | quote }}
- name: DELEGATION_FLOW
  value: {{ .Values.delegation.flow | quote }}
- name: DELEGATION_TOKEN_URL
  value: {{ required "delegation.tokenUrl (or global.idp.tokenUrl) is required when delegation is on" (.Values.delegation.tokenUrl | default (((.Values.global).idp | default dict).tokenUrl)) | quote }}
- name: DELEGATION_CLIENT_ID
  value: {{ required "delegation.clientId is required when delegation is on" .Values.delegation.clientId | quote }}
- name: DELEGATION_CLIENT_SECRET_FILE
  value: /var/run/secrets/delegation/client-secret
- name: DELEGATION_AUDIENCE
  value: {{ .Values.delegation.audience | quote }}
- name: DELEGATION_SCOPE
  value: {{ .Values.delegation.scope | quote }}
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
{{- if ne (toString .Values.delegation.mode) "off" }}
- { name: delegation-secret, mountPath: /var/run/secrets/delegation, readOnly: true }
{{- end }}
{{- if not .Values.gateway.apiKeySecret.name }}
- { name: gateway-token, mountPath: /var/run/secrets/einfachllm, readOnly: true }
{{- end }}
{{- end -}}

{{- define "agent.volumes" -}}
- name: tmp
  emptyDir: {}
{{- if ne (toString .Values.delegation.mode) "off" }}
- name: delegation-secret
  secret:
    secretName: {{ required "delegation.clientSecret.name is required when delegation is on" .Values.delegation.clientSecret.name }}
    items:
      - { key: {{ .Values.delegation.clientSecret.key }}, path: client-secret }
{{- end }}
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

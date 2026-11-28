{{- define "app.name" -}}
{{- default .Release.Name .Values.nameOverride | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{- define "app.agentNamespace" -}}
{{- default .Release.Namespace .Values.agent.namespace -}}
{{- end -}}

{{/* The agent's service: its card advertises <name>.<namespace>.svc, and the
app sends tokens only to that same origin. */}}
{{- define "app.agentUrl" -}}
{{- .Values.agent.url | default (printf "http://%s.%s.svc:%v" .Values.agent.name (include "app.agentNamespace" .) .Values.agent.port) -}}
{{- end -}}

{{- define "app.image" -}}
{{- $g := (.Values.global).image | default dict -}}
{{- printf "%s:%s" ($g.app | default .Values.image.repository) ($g.tag | default .Values.image.tag) -}}
{{- end -}}

{{- define "app.selector" -}}
app.kubernetes.io/name: agent-app
app.kubernetes.io/instance: {{ include "app.name" . }}
{{- end -}}

{{- define "app.labels" -}}
{{ include "app.selector" . }}
app.kubernetes.io/component: web
{{- end -}}

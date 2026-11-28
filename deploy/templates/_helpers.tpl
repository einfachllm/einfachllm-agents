{{- define "platform.selector" -}}
app.kubernetes.io/name: {{ .component }}
app.kubernetes.io/instance: {{ .ctx.Release.Name }}
{{- end -}}

{{- define "platform.labels" -}}
{{ include "platform.selector" . }}
app.kubernetes.io/part-of: einfachllm-agents
{{- end -}}

{{- define "platform.dnsEgress" -}}
- to:
    - namespaceSelector:
        matchLabels: { kubernetes.io/metadata.name: kube-system }
      podSelector:
        matchLabels: { k8s-app: kube-dns }
  ports: [{ port: 53, protocol: UDP }, { port: 53, protocol: TCP }]
{{- end -}}

{{- define "platform.apiServerEgress" -}}
{{- if .Values.k8sMcp.apiServerCidrs }}
- to:
    {{- range .Values.k8sMcp.apiServerCidrs }}
    - ipBlock: { cidr: {{ . }} }
    {{- end }}
  ports: [{ port: 443 }, { port: 6443 }]
{{- else }}
- ports: [{ port: 443 }, { port: 6443 }]
{{- end }}
{{- end -}}

{{/* The setup plan (einfachllm_agent.provision) from the values: the same
names and addresses the subcharts create. */}}
{{- define "platform.plan" -}}
{{- $ns := .Release.Namespace -}}
{{- $g := .Values.global -}}
{{- $p := .Values.provision -}}
{{- $models := list $g.model -}}
{{- $sa := printf "system:serviceaccount:%s:" $ns -}}
{{- $plan := dict
  "org" $p.org
  "owner" (required "provision.owner is required: the person who answers for the agents" $p.owner)
  "workload_issuer" (dict "id" $p.workloadIssuer.id "audience" $p.workloadIssuer.audience "from_cluster" true)
  "delegation_issuer" (dict
      "id" $p.delegationIssuer.id
      "issuer" (required "global.idp.issuer is required" $g.idp.issuer)
      "audience" $p.delegationIssuer.audience
      "discovery" true
      "user_claim" $p.delegationIssuer.userClaim)
  "mcp_servers" (list (dict "id" "k8s" "region" $p.region "base_url" (printf "http://k8s-mcp.%s.svc:9001/mcp" $ns)))
  "a2a_agents" (list (dict "id" "deploy-watcher" "region" $p.region "base_url" (printf "http://deploy-watcher.%s.svc:%v/" $ns (index .Values "deploy-watcher" "a2a" "port"))))
  "agents" (list
    (dict "id" "ops-assistant"
          "description" "Answers questions about Kubernetes deployments for the signed-in person"
          "models" $models
          "calls" (list "deploy-watcher")
          "workload_subject" (print $sa "ops-assistant")
          "delegation" (dict "client_id" (index .Values "ops-assistant" "delegation" "clientId") "teams" $p.delegationTeams))
    (dict "id" "deploy-watcher"
          "description" "Checks Kubernetes deployments, read-only, only within a chain"
          "a2a_agent" "deploy-watcher"
          "chain_only" true
          "models" $models
          "mcp_servers" (list "k8s")
          "workload_subject" (print $sa "deploy-watcher")))
-}}
{{- if $p.ownerEmail }}{{- $_ := set $plan "owner_email" $p.ownerEmail -}}{{- end -}}
{{- toPrettyJson $plan -}}
{{- end -}}

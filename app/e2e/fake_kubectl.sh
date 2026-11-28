#!/usr/bin/env bash
# A stand-in for `kubectl` behind the real k8s-mcp server (KUBECTL_BIN), so the
# end-to-end test needs no cluster. Namespace shop has two deployments: web
# (healthy) and api (crash-looping, wrong config).
set -euo pipefail
case "${1:-} ${2:-}" in
  "get deployments")
    cat <<'EOF'
{"items":[
 {"metadata":{"name":"web","generation":3,"creationTimestamp":"2026-11-20T10:00:00Z"},
  "spec":{"replicas":2,"template":{"spec":{"containers":[{"image":"shop/web:1.4.0"}]}}},
  "status":{"replicas":2,"readyReplicas":2,"availableReplicas":2,"updatedReplicas":2,"observedGeneration":3}},
 {"metadata":{"name":"api","generation":5,"creationTimestamp":"2026-11-20T10:00:00Z"},
  "spec":{"replicas":2,"template":{"spec":{"containers":[{"image":"shop/api:2.0.1"}]}}},
  "status":{"replicas":2,"readyReplicas":0,"availableReplicas":0,"updatedReplicas":2,"unavailableReplicas":2,"observedGeneration":5,
   "conditions":[{"type":"Available","status":"False","reason":"MinimumReplicasUnavailable"}]}}]}
EOF
    ;;
  "get pods")
    cat <<'EOF'
{"items":[
 {"metadata":{"name":"api-7d9f-x2","ownerReferences":[{"kind":"ReplicaSet","name":"api-7d9f"}],"creationTimestamp":"2026-11-28T09:00:00Z"},
  "spec":{"nodeName":"node-1"},
  "status":{"phase":"Running","containerStatuses":[{"name":"api","ready":false,"restartCount":14,
   "state":{"waiting":{"reason":"CrashLoopBackOff"}},"lastState":{"terminated":{"reason":"Error","exitCode":1}}}]}}]}
EOF
    ;;
  "get events")
    echo '{"items":[{"type":"Warning","reason":"BackOff","involvedObject":{"kind":"Pod","name":"api-7d9f-x2"},"message":"Back-off restarting failed container api","count":14,"lastTimestamp":"2026-11-28T09:30:00Z"}]}'
    ;;
  "logs "*)
    echo 'FATAL config: DATABASE_URL is not set'
    ;;
  *)
    echo "fake kubectl: unsupported: $*" >&2; exit 1 ;;
esac

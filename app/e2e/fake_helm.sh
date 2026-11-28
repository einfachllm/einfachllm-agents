#!/usr/bin/env bash
# A stand-in for `helm` behind the real helm-mcp server (HELM_BIN), so the
# end-to-end test needs no cluster. It knows one release, web in demo, and
# appends every real (non-dry-run) rollback to $FAKE_HELM_LOG.
set -euo pipefail
cmd="${1:-}"; shift || true
case "$cmd" in
  list)
    echo '[{"name":"web","namespace":"demo","revision":"2","status":"failed","chart":"web-1.3.0"}]' ;;
  status)
    echo '{"name":"web","namespace":"demo","version":2,"info":{"status":"failed","description":"Upgrade \"web\" failed","last_deployed":"2026-11-27T10:00:00Z"},"chart":{"metadata":{"name":"web","version":"1.3.0"}}}' ;;
  history)
    echo '[{"revision":1,"status":"superseded","chart":"web-1.2.0","description":"Install complete"},{"revision":2,"status":"failed","chart":"web-1.3.0","description":"Upgrade failed"}]' ;;
  rollback)
    if [[ " $* " == *" --dry-run "* ]]; then
      echo "Rollback was a success! Happy Helming! (dry run)"
    else
      echo "rollback $*" >> "${FAKE_HELM_LOG:-/dev/null}"
      echo "Rollback was a success! Happy Helming!"
    fi ;;
  *)
    echo "fake helm: unsupported command $cmd" >&2; exit 1 ;;
esac

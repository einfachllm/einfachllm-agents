"""Read-only Kubernetes tools as an MCP server: deployments, pods, events, logs.

    python -m tools.k8s_mcp.server         # MCP_PORT default 9001

Runs `kubectl` with this process's credentials (its ServiceAccount, bound to
the `view` role in the watched namespaces). Answers are summaries, not raw
objects: what a person checks when judging whether a deployment is healthy.
See tools/common.py for what every tool server here shares.
KUBECTL_BIN: kubectl binary (default "kubectl").
"""

from __future__ import annotations

import os
import re
from datetime import datetime, timezone

from mcp.server.mcpserver import MCPServer

from tools.common import DNS_LABEL, READ, Refused, check_name, check_namespace, run_cli, serve

KUBECTL = os.environ.get("KUBECTL_BIN", "kubectl")
MAX_LOG_LINES = 200
# Label selector syntax: keys, values, =, ==, !=, in/notin (...), !key, commas.
SELECTOR = re.compile(r"^[A-Za-z0-9!][A-Za-z0-9_.\-/=!,() ]{0,499}$")

mcp = MCPServer("k8s", instructions="Read-only view of deployments, pods, events and logs.")


async def _get(*args: str) -> dict:
    return await run_cli(KUBECTL, "get", *args, "-o", "json")


def _age(ts: str | None) -> str | None:
    if not ts:
        return None
    try:
        then = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        return ts
    secs = int((datetime.now(timezone.utc) - then).total_seconds())
    for unit, size in (("d", 86400), ("h", 3600), ("m", 60)):
        if secs >= size:
            return f"{secs // size}{unit}"
    return f"{secs}s"


def _conditions(obj: dict) -> list[dict]:
    return [
        {k: c.get(k) for k in ("type", "status", "reason", "message") if c.get(k) is not None}
        for c in (obj.get("status") or {}).get("conditions") or []
    ]


def _deployment_summary(d: dict) -> dict:
    spec, status, meta = d.get("spec") or {}, d.get("status") or {}, d.get("metadata") or {}
    desired = spec.get("replicas", 1)
    summary = {
        "name": meta.get("name"),
        "desired": desired,
        "ready": status.get("readyReplicas", 0),
        "available": status.get("availableReplicas", 0),
        "updated": status.get("updatedReplicas", 0),
        "unavailable": status.get("unavailableReplicas", 0),
        "rollout_observed": status.get("observedGeneration", 0) >= meta.get("generation", 0),
        "paused": bool(spec.get("paused")),
        "images": [c.get("image") for c in ((spec.get("template") or {}).get("spec") or {}).get("containers", [])],
        "conditions": _conditions(d),
        "age": _age(meta.get("creationTimestamp")),
    }
    summary["healthy"] = (
        summary["ready"] >= desired and summary["available"] >= desired and summary["rollout_observed"]
    )
    return summary


def _pod_summary(p: dict) -> dict:
    meta, status = p.get("metadata") or {}, p.get("status") or {}
    containers = []
    for cs in status.get("containerStatuses") or []:
        state = cs.get("state") or {}
        last = (cs.get("lastState") or {}).get("terminated") or {}
        entry = {"name": cs.get("name"), "ready": cs.get("ready"), "restarts": cs.get("restartCount", 0)}
        if "waiting" in state:
            entry["waiting"] = {k: state["waiting"].get(k) for k in ("reason", "message") if state["waiting"].get(k)}
        if "terminated" in state:
            entry["terminated"] = {k: state["terminated"].get(k) for k in ("reason", "exitCode")}
        if last:
            entry["last_terminated"] = {k: last.get(k) for k in ("reason", "exitCode", "finishedAt")}
        containers.append(entry)
    owners = [f"{o.get('kind')}/{o.get('name')}" for o in meta.get("ownerReferences") or []]
    return {
        "name": meta.get("name"),
        "phase": status.get("phase"),
        "reason": status.get("reason"),
        "owner": owners[0] if owners else None,
        "node": (p.get("spec") or {}).get("nodeName"),
        "containers": containers,
        "conditions": [c for c in _conditions(p) if c.get("status") != "True"],
        "age": _age(meta.get("creationTimestamp")),
    }


@mcp.tool(annotations=READ)
async def list_deployments(namespace: str) -> dict:
    """Every deployment in a namespace with desired/ready/available/updated
    replicas, whether the latest rollout was observed, images, conditions,
    and a `healthy` verdict (all replicas ready and available, rollout observed)."""
    check_namespace(namespace)
    res = await _get("deployments", "-n", namespace)
    if res.get("ok"):
        res["result"] = [_deployment_summary(d) for d in res["result"].get("items", [])]
    return res


@mcp.tool(annotations=READ)
async def list_pods(namespace: str, label_selector: str = "") -> dict:
    """Pods in a namespace (optionally by label selector, e.g. `app=web`): phase,
    owner, per-container ready/restarts/waiting reason (CrashLoopBackOff,
    ImagePullBackOff, ...), last termination, and conditions that are not True."""
    check_namespace(namespace)
    args = ["pods", "-n", namespace]
    if label_selector:
        if not SELECTOR.fullmatch(label_selector):
            raise Refused(f"label_selector {label_selector!r} is not a label selector like app=web")
        args.append(f"--selector={label_selector}")
    res = await _get(*args)
    if res.get("ok"):
        res["result"] = [_pod_summary(p) for p in res["result"].get("items", [])]
    return res


@mcp.tool(annotations=READ)
async def recent_events(namespace: str, warnings_only: bool = True, object_name: str = "") -> dict:
    """The 40 most recent events in a namespace, newest first; by default only
    warnings. `object_name` narrows to events about one object (a pod or a
    deployment name)."""
    check_namespace(namespace)
    res = await _get("events", "-n", namespace)
    if not res.get("ok"):
        return res
    events = []
    for e in res["result"].get("items", []):
        obj = e.get("involvedObject") or {}
        if warnings_only and e.get("type") != "Warning":
            continue
        if object_name and not (obj.get("name") or "").startswith(object_name):
            continue
        last = e.get("lastTimestamp") or e.get("eventTime") or (e.get("metadata") or {}).get("creationTimestamp")
        events.append({
            "type": e.get("type"),
            "reason": e.get("reason"),
            "object": f"{obj.get('kind')}/{obj.get('name')}",
            "message": (e.get("message") or "")[:500],
            "count": e.get("count", 1),
            "last_seen": last,
            "ago": _age(last),
        })
    events.sort(key=lambda ev: ev["last_seen"] or "", reverse=True)
    res["result"] = events[:40]
    return res


@mcp.tool(annotations=READ)
async def pod_logs(name: str, namespace: str, container: str = "", tail: int = 50, previous: bool = False) -> dict:
    """The last `tail` log lines (at most 200) of a pod's container. Set
    previous=true for the run before the last restart, the usual place to see
    why a crash-looping container died."""
    check_namespace(namespace)
    check_name(name, "pod name")
    args = ["logs", "-n", namespace, f"--tail={max(1, min(int(tail), MAX_LOG_LINES))}"]
    if container:
        check_name(container, "container name", DNS_LABEL)
        args.append(f"--container={container}")
    if previous:
        args.append("--previous")
    # `--` ends the flags: the pod name is positional, whatever it holds.
    return await run_cli(KUBECTL, *args, "--", name, parse_json=False)


if __name__ == "__main__":
    serve(mcp, default_port=9001)

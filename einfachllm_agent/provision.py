"""Set up the gateway for a set of agents, from one plan, idempotently.

    EINFACHLLM_URL=http://einfachllm:8000 EINFACHLLM_ADMIN_KEY=... \\
        python -m einfachllm_agent.provision plan.json

Run it once after installing, and again after every change: it compares and
changes only what differs, so a re-run is a no-op. The platform chart
(`deploy/`) runs it as a Helm hook with a plan built from its values.

What it does, in this order:
1. Gateway config (the metadata document, then one reload):
   - MCP servers (`upstreams.mcp.servers`) and A2A agents (`upstreams.a2a.agents`);
   - trust for the cluster's ServiceAccount tokens (`access.workload_identity`),
     read from the cluster itself when `workload_issuer.from_cluster` is set:
     the issuer and its key set, so the gateway needs no access to the API
     server;
   - the delegation issuer (`access.delegation`), when given.
2. Teams the plan names as delegation teams, if missing (empty: their
   members come from SSO or the admin UI).
3. Per agent: the identity with its key (`PUT /admin/api/agents/{id}`), the key
   brought to the plan (models, A2A agents, delegation client), the agent's
   delegation teams and chain-only flag, and a tool-access policy on the
   agent's own team.

Tool access in a chain is the intersection of every agent on it, so an
agent's policy allows its own MCP servers and those of every agent it calls
(transitively): the assistant that only asks the watcher still needs `k8s`
in its ceiling, or the watcher could not use it within the assistant's chain.

The plan (JSON):

    {"org": "acme", "owner": "alice", "owner_email": "alice@acme.example",
     "workload_issuer": {"id": "cluster", "audience": "einfachllm", "from_cluster": true},
     "delegation_issuer": {"id": "keycloak", "issuer": "https://sso/realms/acme",
                           "audience": "einfachllm-gateway", "discovery": true,
                           "user_claim": "preferred_username"},
     "mcp_servers": [{"id": "k8s", "region": "local", "base_url": "http://k8s-mcp:9001/mcp"}],
     "a2a_agents":  [{"id": "deploy-watcher", "region": "local", "base_url": "http://deploy-watcher:8080/"}],
     "agents": [
       {"id": "ops-assistant", "description": "...", "models": ["gpt-eu"],
        "calls": ["deploy-watcher"],
        "workload_subject": "system:serviceaccount:agents:ops-assistant",
        "delegation": {"client_id": "ops-assistant", "teams": ["ops"]}},
       {"id": "deploy-watcher", "a2a_agent": "deploy-watcher", "chain_only": true,
        "models": ["gpt-eu"], "mcp_servers": ["k8s"],
        "workload_subject": "system:serviceaccount:agents:deploy-watcher"}]}

`calls` names agents of this plan by id; their `a2a_agent` is what the
gateway's `/a2a/<id>` serves. An agent without `workload_subject` gets a key
with a secret, printed once on stdout (store it in a Secret).
"""

from __future__ import annotations

import copy
import json
import os
import sys
from pathlib import Path
from typing import Any

import httpx

SA_DIR = Path("/var/run/secrets/kubernetes.io/serviceaccount")


class ProvisionError(Exception):
    pass


def log(message: str) -> None:
    print(message, flush=True)


class Admin:
    """The gateway's admin API with the master key or an admin's key."""

    def __init__(self, url: str, key: str, client: httpx.Client | None = None):
        self.url = url.rstrip("/")
        self.client = client or httpx.Client(timeout=30.0)
        self.headers = {"Authorization": f"Bearer {key}"}

    def call(self, method: str, path: str, body: Any = None, ok: tuple[int, ...] = (200, 201)) -> Any:
        resp = self.client.request(method, self.url + path, headers=self.headers,
                                   json=body if body is not None else None)
        if resp.status_code not in ok:
            raise ProvisionError(f"{method} {path}: HTTP {resp.status_code}: {resp.text[:500]}")
        return resp.json() if resp.content else None


# ---- 1. gateway config ---------------------------------------------------------

def cluster_issuer(audience: str, issuer_id: str) -> dict:
    """The workload issuer of the cluster this runs in: its `iss` and key set,
    read from the API server with this pod's ServiceAccount token (bound to the
    `system:service-account-issuer-discovery` role)."""
    token = (SA_DIR / "token").read_text().strip()
    # What the kubelet sets in every pod; the service name as a fallback.
    host = os.environ.get("KUBERNETES_SERVICE_HOST", "kubernetes.default.svc")
    port = os.environ.get("KUBERNETES_SERVICE_PORT", "443")
    api = f"https://[{host}]:{port}" if ":" in host else f"https://{host}:{port}"
    with httpx.Client(verify=str(SA_DIR / "ca.crt"), timeout=15.0,
                      headers={"Authorization": f"Bearer {token}"}) as c:
        discovery = c.get(f"{api}/.well-known/openid-configuration")
        discovery.raise_for_status()
        jwks = c.get(f"{api}/openid/v1/jwks")
        jwks.raise_for_status()
    return {"id": issuer_id, "issuer": discovery.json()["issuer"], "audience": audience, "jwks": jwks.json()}


def _upsert(items: list, entry: dict) -> bool:
    """Put `entry` into the list by id; True when that changed anything."""
    for i, item in enumerate(items):
        if item.get("id") == entry["id"]:
            merged = {**item, **entry}
            if merged == item:
                return False
            items[i] = merged
            return True
    items.append(entry)
    return True


def _path(doc: dict, *keys: str) -> list:
    node = doc
    for key in keys[:-1]:
        node = node.setdefault(key, {})
    return node.setdefault(keys[-1], [])


def desired_config(doc: dict, plan: dict, workload_issuer: dict | None) -> tuple[dict, list[str]]:
    """The metadata document with the plan's entries, and what changed."""
    doc = copy.deepcopy(doc)
    changed = []
    for server in plan.get("mcp_servers", []):
        if _upsert(_path(doc, "upstreams", "mcp", "servers"), server):
            changed.append(f"mcp server {server['id']}")
    for agent in plan.get("a2a_agents", []):
        if _upsert(_path(doc, "upstreams", "a2a", "agents"), agent):
            changed.append(f"a2a agent {agent['id']}")
    if workload_issuer:
        if _upsert(_path(doc, "access", "workload_identity", "issuers"), workload_issuer):
            changed.append(f"workload issuer {workload_issuer['id']}")
    if plan.get("delegation_issuer"):
        if _upsert(_path(doc, "access", "delegation", "issuers"), plan["delegation_issuer"]):
            changed.append(f"delegation issuer {plan['delegation_issuer']['id']}")
    return doc, changed


def ensure_config(admin: Admin, plan: dict) -> None:
    wi = plan.get("workload_issuer")
    workload_issuer = None
    if wi:
        if wi.get("from_cluster"):
            workload_issuer = cluster_issuer(wi.get("audience", "einfachllm"), wi.get("id", "cluster"))
        else:
            workload_issuer = {k: v for k, v in wi.items() if k != "from_cluster"}
    files = admin.call("GET", "/admin/api/config/files")["files"]
    meta = next(f for f in files if f["name"] == "metadata.json")
    doc, changed = desired_config(json.loads(meta["content"]), plan, workload_issuer)
    if not changed:
        log("config: unchanged")
        return
    admin.call("PUT", "/admin/api/config/files/metadata.json",
               {"content": json.dumps(doc, indent=2), "revision": meta["revision"]})
    admin.call("POST", "/admin/reload")
    log("config: " + ", ".join(changed) + "; reloaded")


# ---- 2. owner and teams ---------------------------------------------------------------

def ensure_owner(admin: Admin, plan: dict) -> None:
    """The person who answers for the agents must exist. With `owner_email` the
    plan creates them (they sign in through SSO later); otherwise it stops."""
    resp = admin.client.get(f"{admin.url}/admin/api/users/{plan['owner']}", headers=admin.headers)
    if resp.status_code == 200:
        return
    if resp.status_code != 404:
        raise ProvisionError(f"GET /admin/api/users/{plan['owner']}: HTTP {resp.status_code}: {resp.text[:300]}")
    if not plan.get("owner_email"):
        raise ProvisionError(f"the owner {plan['owner']!r} does not exist in the gateway: create them, "
                             "or give owner_email to let this create them")
    admin.call("POST", "/admin/api/users",
               {"id": plan["owner"], "org": plan["org"], "type": "human", "email": plan["owner_email"]})
    log(f"owner {plan['owner']}: created")


def ensure_teams(admin: Admin, plan: dict) -> None:
    wanted = sorted({t for a in plan["agents"] for t in (a.get("delegation") or {}).get("teams", [])})
    if not wanted:
        return
    existing = admin.call("GET", "/admin/api/teams")
    existing_ids = {t["id"] for t in (existing.get("teams", existing) if isinstance(existing, dict) else existing)}
    for team in wanted:
        if team not in existing_ids:
            admin.call("POST", "/admin/api/teams", {"id": team, "org": plan["org"], "name": team})
            log(f"team {team}: created (add its members through SSO or the admin UI)")


# ---- 3. agents --------------------------------------------------------------------

def tool_servers(plan: dict) -> dict[str, list[str]]:
    """Each agent's MCP servers: its own and those of every agent it calls."""
    by_id = {a["id"]: a for a in plan["agents"]}
    memo: dict[str, set[str]] = {}

    def walk(agent_id: str, path: tuple[str, ...]) -> set[str]:
        if agent_id in path:
            raise ProvisionError(f"agents call each other in a loop: {' -> '.join(path + (agent_id,))}")
        if agent_id not in memo:
            agent = by_id.get(agent_id)
            if agent is None:
                raise ProvisionError(f"agent {path[-1]} calls {agent_id}, which is not in the plan")
            servers = set(agent.get("mcp_servers", []))
            for callee in agent.get("calls", []):
                servers |= walk(callee, path + (agent_id,))
            memo[agent_id] = servers
        return memo[agent_id]

    return {a["id"]: sorted(walk(a["id"], ())) for a in plan["agents"]}


def a2a_id(plan: dict, agent_id: str) -> str:
    for agent in plan["agents"]:
        if agent["id"] == agent_id:
            if not agent.get("a2a_agent"):
                raise ProvisionError(f"agent {agent_id} is called by another but has no a2a_agent")
            return agent["a2a_agent"]
    raise ProvisionError(f"unknown agent {agent_id}")


def ensure_agent(admin: Admin, plan: dict, agent: dict, servers: list[str], issuer_id: str | None,
                 delegation_issuer: str | None) -> None:
    aid = agent["id"]
    calls = [a2a_id(plan, c) for c in agent.get("calls", [])]
    if not calls and agent.get("a2a_agent"):
        # An empty allowlist means every agent. Naming only the agent itself
        # means none: the gateway refuses a send to an agent already on the
        # chain (a loop).
        calls = [agent["a2a_agent"]]
    delegation = agent.get("delegation") or {}
    delegation_client = (
        {"issuer": delegation_issuer, "client_id": delegation["client_id"]} if delegation.get("client_id") else None
    )
    if delegation_client and not delegation_issuer:
        raise ProvisionError(f"agent {aid} acts for people, but the plan has no delegation_issuer")
    key: dict[str, Any] = {"name": aid, "allowed_models": agent.get("models", []), "allowed_a2a_agents": calls,
                           "delegation_client": delegation_client}
    if agent.get("workload_subject"):
        if not issuer_id:
            raise ProvisionError(f"agent {aid} has a workload_subject, but the plan has no workload_issuer")
        key["workload"] = {"issuer": issuer_id, "subject": agent["workload_subject"]}
    body = {"org": plan["org"], "owner": plan["owner"], "description": agent.get("description"), "key": key}
    if agent.get("a2a_agent"):
        body["a2a_agent"] = agent["a2a_agent"]
    if agent.get("chain_only"):
        body["chain_only"] = True
    res = admin.call("PUT", f"/admin/api/agents/{aid}", body)
    outcome = res.get("outcome")
    log(f"agent {aid}: {outcome}")
    if res.get("key", {}).get("key"):
        log(f"agent {aid}: new key (shown once): {res['key']['key']}")
    # A re-run does not apply the key settings: bring the live key to the plan.
    if outcome == "unchanged":
        admin.call("PATCH", f"/admin/keys/{res['key']['id']}",
                   {"allowed_models": key["allowed_models"], "allowed_a2a_agents": calls,
                    "delegation_client": delegation_client})
    admin.call("PATCH", f"/admin/api/users/{aid}",
               {"delegation_teams": delegation.get("teams", []), "chain_only": bool(agent.get("chain_only"))})
    ensure_tool_policy(admin, res.get("team") or aid, f"agent-{aid}-tools", servers)


def ensure_tool_policy(admin: Admin, team: str, name: str, servers: list[str]) -> None:
    body = {"servers": {"allow": servers, "deny": []}}
    policies = admin.call("GET", "/admin/api/policies")["tool_access_policies"]
    policy = next((p for p in policies if p["name"] == name), None)
    if policy is None:
        created = admin.call("POST", "/admin/api/policies", {"name": name, "kind": "tool_access", **body})
        admin.call("POST", f"/admin/api/policies/{created['id']}/activate", {})
        log(f"policy {name}: created, allows {servers or 'no MCP server'}")
    elif (policy.get("active") or {}).get("body") != body:
        admin.call("PUT", f"/admin/api/policies/{policy['id']}/draft", body)
        admin.call("POST", f"/admin/api/policies/{policy['id']}/activate", {})
        log(f"policy {name}: updated, allows {servers or 'no MCP server'}")
    attached = policy and any(a.get("scope") == "team" and a.get("id") == team for a in policy.get("attachments", []))
    if not attached:
        admin.call("PUT", f"/admin/api/teams/{team}/tool-policy", {"policy": name})
        log(f"policy {name}: attached to team {team}")


def provision(admin: Admin, plan: dict) -> None:
    for field in ("org", "owner", "agents"):
        if not plan.get(field):
            raise ProvisionError(f"the plan needs {field!r}")
    servers = tool_servers(plan)  # checks calls before anything changes
    ensure_config(admin, plan)
    ensure_owner(admin, plan)
    ensure_teams(admin, plan)
    issuer_id = (plan.get("workload_issuer") or {}).get("id")
    delegation_issuer = (plan.get("delegation_issuer") or {}).get("id")
    # Called agents first, so the A2A links exist when a caller names them.
    for agent in sorted(plan["agents"], key=lambda a: len(a.get("calls", []))):
        ensure_agent(admin, plan, agent, servers[agent["id"]], issuer_id, delegation_issuer)
    log("done")


def main() -> None:
    if len(sys.argv) != 2:
        sys.exit("usage: python -m einfachllm_agent.provision <plan.json>")
    plan = json.loads(Path(sys.argv[1]).read_text())
    key_file = os.environ.get("EINFACHLLM_ADMIN_KEY_FILE")
    key = Path(key_file).read_text().strip() if key_file else os.environ.get("EINFACHLLM_ADMIN_KEY", "")
    url = os.environ.get("EINFACHLLM_URL", "")
    if not key or not url:
        sys.exit("set EINFACHLLM_URL and EINFACHLLM_ADMIN_KEY (or EINFACHLLM_ADMIN_KEY_FILE)")
    try:
        provision(Admin(url, key), plan)
    except ProvisionError as e:
        sys.exit(f"provision failed: {e}")


if __name__ == "__main__":
    main()

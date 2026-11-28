"""The provisioning plan logic (the API calls themselves are covered by the
end-to-end run against a gateway, app/e2e/README.md)."""

from __future__ import annotations

import json

import httpx
import pytest

from einfachllm_agent.provision import Admin, ProvisionError, desired_config, ensure_agent, provision, tool_servers

PLAN = {
    "org": "acme", "owner": "alice",
    "agents": [
        {"id": "assistant", "calls": ["watcher"], "delegation": {"client_id": "assistant", "teams": ["ops"]}},
        {"id": "watcher", "a2a_agent": "deploy-watcher", "chain_only": True, "mcp_servers": ["k8s"], "calls": ["logs"]},
        {"id": "logs", "a2a_agent": "logs", "mcp_servers": ["loki"]},
    ],
}


def test_tool_servers_include_every_called_agent():
    # In a chain every agent's ceiling must allow what the agents below use.
    assert tool_servers(PLAN) == {"assistant": ["k8s", "loki"], "watcher": ["k8s", "loki"], "logs": ["loki"]}


def test_a_loop_or_an_unknown_callee_stops_before_anything_changes():
    loop = {**PLAN, "agents": [{"id": "a", "calls": ["b"]}, {"id": "b", "calls": ["a"]}]}
    with pytest.raises(ProvisionError, match="loop"):
        tool_servers(loop)
    unknown = {**PLAN, "agents": [{"id": "a", "calls": ["nobody"]}]}
    with pytest.raises(ProvisionError, match="not in the plan"):
        tool_servers(unknown)


def test_desired_config_upserts_by_id_and_reports_only_changes():
    doc = {"upstreams": {"mcp": {"servers": [{"id": "k8s", "region": "local", "base_url": "http://old/mcp"}]}}}
    plan = {"mcp_servers": [{"id": "k8s", "region": "local", "base_url": "http://new/mcp"}],
            "a2a_agents": [{"id": "deploy-watcher", "region": "local", "base_url": "http://w:8080/"}],
            "delegation_issuer": {"id": "keycloak", "issuer": "https://sso/realms/a", "audience": "gw"}}
    issuer = {"id": "cluster", "issuer": "https://kubernetes.default.svc", "audience": "einfachllm", "jwks": {"keys": []}}
    new, changed = desired_config(doc, plan, issuer)
    assert changed == ["mcp server k8s", "a2a agent deploy-watcher", "workload issuer cluster", "delegation issuer keycloak"]
    assert new["upstreams"]["mcp"]["servers"] == [{"id": "k8s", "region": "local", "base_url": "http://new/mcp"}]
    assert new["access"]["workload_identity"]["issuers"] == [issuer]
    assert doc["upstreams"]["mcp"]["servers"][0]["base_url"] == "http://old/mcp", "the input is not changed"
    again, changed = desired_config(new, plan, issuer)
    assert changed == [] and again == new


def test_desired_config_keeps_entries_and_fields_it_does_not_name():
    doc = {"upstreams": {"mcp": {"servers": [{"id": "other", "base_url": "x"},
                                             {"id": "k8s", "base_url": "a", "new_tools": "pending"}]}}}
    new, _ = desired_config(doc, {"mcp_servers": [{"id": "k8s", "base_url": "b"}]}, None)
    assert new["upstreams"]["mcp"]["servers"] == [{"id": "other", "base_url": "x"},
                                                  {"id": "k8s", "base_url": "b", "new_tools": "pending"}]


class Recorder:
    """A fake admin API: records calls, answers what ensure_agent needs."""

    def __init__(self, outcome="created"):
        self.calls = []
        self.outcome = outcome

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else None
        self.calls.append((request.method, request.url.path, body))
        path = request.url.path
        if request.method == "PUT" and path.startswith("/admin/api/agents/"):
            key = {"id": "key-1", "prefix": "ein_x", "name": body["key"]["name"]}
            return httpx.Response(200, json={"outcome": self.outcome, "team": path.rsplit("/", 1)[1], "key": key})
        if path == "/admin/api/policies" and request.method == "GET":
            return httpx.Response(200, json={"tool_access_policies": []})
        if path == "/admin/api/policies" and request.method == "POST":
            return httpx.Response(201, json={"id": "pol-1"})
        return httpx.Response(200, json={})


def admin(recorder):
    return Admin("http://gw", "master", httpx.Client(transport=httpx.MockTransport(recorder)))


def test_a_caller_gets_its_callees_and_the_delegation_client():
    rec = Recorder()
    ensure_agent(admin(rec), PLAN, PLAN["agents"][0], ["k8s", "loki"], None, "keycloak")
    method, path, body = rec.calls[0]
    assert (method, path) == ("PUT", "/admin/api/agents/assistant")
    assert body["key"]["allowed_a2a_agents"] == ["deploy-watcher"]
    assert body["key"]["delegation_client"] == {"issuer": "keycloak", "client_id": "assistant"}
    assert ("PATCH", "/admin/api/users/assistant", {"delegation_teams": ["ops"], "chain_only": False}) in rec.calls
    assert ("POST", "/admin/api/policies", {"name": "agent-assistant-tools", "kind": "tool_access",
                                            "servers": {"allow": ["k8s", "loki"], "deny": []}}) in rec.calls
    assert ("PUT", "/admin/api/teams/assistant/tool-policy", {"policy": "agent-assistant-tools"}) in rec.calls


def test_an_agent_that_calls_nobody_may_reach_no_other_agent():
    # An empty allowlist would mean every agent.
    rec = Recorder()
    ensure_agent(admin(rec), PLAN, PLAN["agents"][2], ["loki"], None, None)
    assert rec.calls[0][2]["key"]["allowed_a2a_agents"] == ["logs"]


def test_a_rerun_brings_the_live_key_to_the_plan():
    rec = Recorder(outcome="unchanged")
    ensure_agent(admin(rec), PLAN, PLAN["agents"][1], ["k8s", "loki"], None, None)
    patch = [c for c in rec.calls if c[0] == "PATCH" and c[1] == "/admin/keys/key-1"]
    assert patch == [("PATCH", "/admin/keys/key-1",
                      {"allowed_models": [], "allowed_a2a_agents": ["logs"], "delegation_client": None})]
    assert ("PATCH", "/admin/api/users/watcher", {"delegation_teams": [], "chain_only": True}) in rec.calls


def test_workload_keys_and_missing_issuers():
    rec = Recorder()
    agent = {"id": "w", "workload_subject": "system:serviceaccount:agents:w"}
    ensure_agent(admin(rec), {**PLAN, "agents": [agent]}, agent, [], "cluster", None)
    assert rec.calls[0][2]["key"]["workload"] == {"issuer": "cluster", "subject": "system:serviceaccount:agents:w"}
    with pytest.raises(ProvisionError, match="workload_issuer"):
        ensure_agent(admin(Recorder()), {**PLAN, "agents": [agent]}, agent, [], None, None)
    with pytest.raises(ProvisionError, match="delegation_issuer"):
        ensure_agent(admin(Recorder()), PLAN, PLAN["agents"][0], [], None, None)


def test_a_plan_without_org_owner_or_agents_is_refused():
    for field in ("org", "owner", "agents"):
        with pytest.raises(ProvisionError, match=field):
            provision(admin(Recorder()), {**PLAN, field: None})

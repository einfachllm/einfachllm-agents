"""Unit tests for the shared agent template (no gateway, no model needed).

    pip install -e ".[test]" && python -m pytest
"""

import asyncio

import pytest
from mcp.types import ToolAnnotations

from einfachllm_agent import (
    Delegation,
    DelegationSettings,
    Gateway,
    GatewaySettings,
    build_agent,
    needs_confirmation,
)
from einfachllm_agent.loader import load_agent

READ = ToolAnnotations(readOnlyHint=True, destructiveHint=False)
WRITE = ToolAnnotations(readOnlyHint=False, destructiveHint=True)


@pytest.mark.parametrize(
    "annotations,args,expected",
    [
        (READ, {}, False),                                  # read-only: never
        ({"readOnlyHint": True}, {}, False),                # wire-format dict
        ({"read_only_hint": True}, {}, False),              # python-name dict
        (ToolAnnotations(destructiveHint=False), {}, False),  # additive write
        (WRITE, {}, True),                                  # destructive write
        (WRITE, {"dry_run": True}, False),                  # a dry run changes nothing
        (WRITE, {"dry_run": "true"}, False),                # models send strings too
        (WRITE, {"dry_run": False}, True),
        (WRITE, {"dry_run": "false"}, True),
        (None, {}, True),                                   # no annotations: ask
        (ToolAnnotations(), {}, True),                      # empty annotations: ask
    ],
)
def test_needs_confirmation(annotations, args, expected):
    assert needs_confirmation(annotations, args) is expected


def test_credential_prefers_token_file_and_rereads_it(tmp_path):
    token = tmp_path / "token"
    token.write_text("first\n")
    settings = GatewaySettings(url="http://gw", model="m", api_key="ein_key", token_file=str(token))
    assert settings.credential() == "first"
    token.write_text("rotated")  # the kubelet rewrites the file
    assert settings.credential() == "rotated"


def test_credential_falls_back_to_key_and_fails_without_any():
    assert GatewaySettings(url="u", model="m", api_key="ein_key", token_file=None).credential() == "ein_key"
    with pytest.raises(RuntimeError):
        GatewaySettings(url="u", model="m", api_key=None, token_file=None).credential()


def test_headers_carry_credential_agent_tag_and_session():
    gw = Gateway("my_agent", GatewaySettings(url="u", model="m", api_key="ein_key", token_file=None),
                 delegation=Delegation(DelegationSettings(mode="off")))

    class Ctx:
        class session:  # noqa: N801 - mimics ReadonlyContext.session
            id = "sess-1"

    assert asyncio.run(gw.headers(Ctx())) == {
        "Authorization": "Bearer ein_key",
        "X-EinfachLLM-Agent": "my_agent",
        "X-EinfachLLM-Session": "sess-1",
    }
    assert "X-EinfachLLM-Session" not in asyncio.run(gw.headers(None))


def test_build_agent_wires_gateway_model_rules_and_namespaces(monkeypatch):
    monkeypatch.setenv("AGENT_NAMESPACES", "shop")
    agent = build_agent(
        name="t",
        description="d",
        instruction="Do the thing.",
        mcp_servers=["k8s"],
        settings=GatewaySettings(url="http://gw:8000", model="gpt-eu", api_key="k", token_file=None),
    )
    assert agent.model.model == "openai/gpt-eu"
    assert "Work only in these namespaces: shop." in agent.instruction
    assert "Platform rules:" in agent.instruction
    assert agent.before_model_callback is not None


@pytest.mark.parametrize("module", ["agents.helm_agent", "agents.deploy_watcher"])
def test_every_example_agent_loads(module, monkeypatch):
    monkeypatch.setenv("EINFACHLLM_API_KEY", "k")
    agent = load_agent(module)
    assert agent.name in ("helm_agent", "deploy_watcher")

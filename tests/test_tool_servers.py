"""The tool servers put model-chosen values on a command line: check that a
value never becomes a flag, a second --set key or a chart from elsewhere.

A fake binary echoes its argv as JSON, so the tests see exactly what the CLI
would get. `test_set_values_reach_helm_literally` uses a real `helm` when one
is on PATH (or HELM_TEST_BIN) and is skipped otherwise.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import sys

import pytest

import tools.common as common
from tools.helm_mcp import server as helm
from tools.k8s_mcp import server as k8s


@pytest.fixture
def echo_bin(tmp_path, monkeypatch):
    script = tmp_path / "echo-argv"
    script.write_text(f"#!{sys.executable}\nimport json, sys\nprint(json.dumps(sys.argv[1:]))\n")
    script.chmod(0o755)
    monkeypatch.setattr(helm, "HELM", str(script))
    monkeypatch.setattr(k8s, "KUBECTL", str(script))
    monkeypatch.setattr(common, "NAMESPACES", {"demo"})
    monkeypatch.setenv("MCP_CHART_SOURCES", "oci://registry.example/charts,internal/")
    return script


def run(coro) -> list[str]:
    res = asyncio.run(coro)
    assert res["ok"], res
    return res["result"]


# ---- helm -------------------------------------------------------------------

def test_names_go_after_the_flag_terminator(echo_bin):
    assert run(helm.release_status("web", "demo")) == ["status", "-n", "demo", "-o", "json", "--", "web"]
    assert run(helm.rollback_release("web", "demo", 3, dry_run=False)) == ["rollback", "-n", "demo", "--", "web", "3"]
    assert run(helm.release_values("web", "demo", revision=2))[-2:] == ["--", "web"]


@pytest.mark.parametrize("name", [
    "--post-renderer=/bin/sh", "-n", "--kubeconfig=/tmp/x", "Web", "web_1", "", "a" * 54, "web;rm", "web\n",
])
def test_release_names_that_are_not_helm_names_are_refused(echo_bin, name):
    for call in (helm.release_status(name, "demo"), helm.release_history(name, "demo"),
                 helm.release_values(name, "demo"), helm.rollback_release(name, "demo", 1)):
        with pytest.raises(ValueError, match="release name"):
            asyncio.run(call)


@pytest.mark.parametrize("namespace", ["--all-namespaces", "-A", "Demo", "demo/x", ""])
def test_namespaces_are_dns_labels(echo_bin, monkeypatch, namespace):
    monkeypatch.setattr(common, "NAMESPACES", set())  # also without an allowlist
    with pytest.raises(ValueError):
        asyncio.run(helm.list_releases(namespace))


def test_namespace_allowlist_still_applies(echo_bin):
    with pytest.raises(ValueError, match="not served"):
        asyncio.run(helm.list_releases("kube-system"))


def test_rollback_revision_must_be_positive(echo_bin):
    for revision in (0, -1, True):
        with pytest.raises(ValueError, match="revision"):
            asyncio.run(helm.rollback_release("web", "demo", revision))


def test_upgrade_args(echo_bin):
    args = run(helm.upgrade_release("web", "oci://registry.example/charts/web", "demo", version="1.4.0",
                                    set_values={"image.tag": "1.4.0", "replicaCount": "3"}))
    assert args == ["upgrade", "-n", "demo", "--reuse-values", "-o", "json", "--version", "1.4.0",
                    "--set", "image.tag=1.4.0", "--set", "replicaCount=3", "--dry-run",
                    "--", "web", "oci://registry.example/charts/web"]


@pytest.mark.parametrize("chart", [
    "oci://evil.example/charts/web",            # another registry
    "oci://registry.example/charts-evil/web",   # prefix without its boundary
    "oci://registry.example/charts/",           # the prefix alone
    "oci://registry.example/charts/../x/web",   # walking out of it
    "internal-evil/web",
    "https://evil.example/web-1.0.0.tgz",
    "/tmp/web",
    "--post-renderer=/bin/sh",
])
def test_charts_only_from_allowed_sources(echo_bin, chart):
    with pytest.raises(ValueError, match="chart"):
        asyncio.run(helm.upgrade_release("web", chart, "demo"))


def test_upgrades_are_off_without_chart_sources(echo_bin, monkeypatch):
    monkeypatch.delenv("MCP_CHART_SOURCES")
    with pytest.raises(ValueError, match="MCP_CHART_SOURCES"):
        asyncio.run(helm.upgrade_release("web", "internal/web", "demo"))


def test_dry_run_is_refused_too_for_a_foreign_chart(echo_bin):
    # The dry run runs without a human's yes and still pulls and renders.
    with pytest.raises(ValueError):
        asyncio.run(helm.upgrade_release("web", "oci://evil.example/x", "demo", dry_run=True))


@pytest.mark.parametrize("version", ["--devel", "latest", "1.2.3;x", ">=1.0"])
def test_versions_are_plain_versions(echo_bin, version):
    with pytest.raises(ValueError, match="version"):
        asyncio.run(helm.upgrade_release("web", "internal/web", "demo", version=version))


@pytest.mark.parametrize("key", ["a=b", "a,b", "--set", "", "a b", "x" * 201])
def test_set_value_keys_are_value_paths(echo_bin, key):
    with pytest.raises(ValueError, match="key"):
        asyncio.run(helm.upgrade_release("web", "internal/web", "demo", set_values={key: "1"}))


def test_set_values_are_escaped(echo_bin):
    args = run(helm.upgrade_release("web", "internal/web", "demo", set_values={"a": "x,b=evil", "c": "{y,z}", "d": "p\\q"}))
    sets = [args[i + 1] for i, a in enumerate(args) if a == "--set"]
    assert sets == ["a=x\\,b=evil", "c=\\{y\\,z\\}", "d=p\\\\q"]
    with pytest.raises(ValueError, match="single-line"):
        asyncio.run(helm.upgrade_release("web", "internal/web", "demo", set_values={"a": "x\ny"}))


HELM_BIN = os.environ.get("HELM_TEST_BIN") or shutil.which("helm")


@pytest.mark.skipif(not HELM_BIN, reason="no helm binary (set HELM_TEST_BIN)")
def test_set_values_reach_helm_literally(tmp_path):
    chart = tmp_path / "t"
    (chart / "templates").mkdir(parents=True)
    (chart / "Chart.yaml").write_text("apiVersion: v2\nname: t\nversion: 0.1.0\n")
    (chart / "templates" / "v.yaml").write_text("values: {{ toJson .Values }}\n")
    values = {"a": "x,b=evil", "c": "{y,z}", "d": "p\\q", "n": "3", "t": "true"}
    sets = [arg for k, v in values.items() for arg in ("--set", f"{k}={helm._set_value(v)}")]
    out = subprocess.run([HELM_BIN, "template", *sets, "--", "r", str(chart)], capture_output=True, text=True, check=True).stdout
    rendered = json.loads(out.split("values: ", 1)[1])
    assert rendered == {"a": "x,b=evil", "c": "{y,z}", "d": "p\\q", "n": 3, "t": True}


# ---- kubectl ------------------------------------------------------------------

def test_pod_logs_args(echo_bin):
    args = json.loads(run(k8s.pod_logs("web-1", "demo", container="app", tail=10, previous=True)))  # logs are text
    assert args == ["logs", "-n", "demo", "--tail=10", "--container=app", "--previous", "--", "web-1"]


@pytest.mark.parametrize("name,container", [
    ("--kubeconfig=/tmp/x", ""), ("-p", ""), ("Web", ""), ("web-1", "--previous"), ("web-1", "a.b"),
])
def test_pod_logs_names_are_checked(echo_bin, name, container):
    with pytest.raises(ValueError, match="name"):
        asyncio.run(k8s.pod_logs(name, "demo", container=container))


def test_label_selector_is_one_flag_value(echo_bin, monkeypatch):
    seen = []

    async def fake_get(*args):
        seen.append(list(args))
        return {"ok": True, "result": {"items": []}}

    monkeypatch.setattr(k8s, "_get", fake_get)
    asyncio.run(k8s.list_pods("demo", label_selector="app in (web),!canary"))
    assert seen == [["pods", "-n", "demo", "--selector=app in (web),!canary"]]
    for bad in ("--all-namespaces", "-A", "app=web;x", "app=web\n"):
        with pytest.raises(ValueError, match="label_selector"):
            asyncio.run(k8s.list_pods("demo", label_selector=bad))


# ---- what the model reads --------------------------------------------------------

def test_a_refusal_reaches_the_model_with_its_reason(echo_bin):
    # The MCP SDK hides the message of any exception but ToolError (a crash);
    # a refusal must say why, so the model can correct the call.
    from mcp.server.mcpserver.exceptions import ToolError, UnexpectedToolError

    with pytest.raises(ToolError) as e:
        asyncio.run(helm.mcp.call_tool("upgrade_release", {"name": "web", "chart": "oci://evil.example/x", "namespace": "demo"}))
    assert not isinstance(e.value, UnexpectedToolError)
    assert "not from an allowed source" in str(e.value)
    with pytest.raises(ToolError) as e:
        asyncio.run(k8s.mcp.call_tool("pod_logs", {"name": "--kubeconfig=/x", "namespace": "demo"}))
    assert not isinstance(e.value, UnexpectedToolError)
    assert "not a valid Kubernetes name" in str(e.value)

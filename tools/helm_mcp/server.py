"""Helm tools as an MCP server: inspect, upgrade and roll back releases.

    python -m tools.helm_mcp.server        # MCP_PORT default 9000

Runs `helm` with this process's Kubernetes credentials (its ServiceAccount);
see tools/common.py for what every tool server here shares.
HELM_BIN: helm binary (default "helm").
MCP_CHART_SOURCES: comma-separated chart reference prefixes `upgrade_release`
may install from, e.g. `oci://registry.example/charts/,internal/`. Empty =
upgrades are refused: a dry run pulls and renders the chart without anyone
confirming, so an open chart argument would let a steered model fetch and
render any chart from anywhere.
"""

import os
import re

from mcp.server.mcpserver import MCPServer

from tools.common import READ, WRITE, check_namespace as _check_namespace, run_cli, serve

HELM = os.environ.get("HELM_BIN", "helm")

# Helm's own rule for release names (pkg/chartutil), at most 53 characters.
RELEASE_NAME = re.compile(r"^(?=.{1,53}$)[a-z0-9]([-a-z0-9]*[a-z0-9])?(\.[a-z0-9]([-a-z0-9]*[a-z0-9])?)*$")
CHART_REF = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/:@+-]*$")
VERSION = re.compile(r"^v?[0-9]+(\.[0-9]+){0,2}([-+][0-9A-Za-z.-]+)*$")
VALUE_KEY = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.\[\]-]{0,199}$")


def chart_sources() -> list[str]:
    """Allowed chart prefixes, each ending in "/" so `internal/` never matches `internal-evil/`."""
    raw = os.environ.get("MCP_CHART_SOURCES", "")
    return [p if p.endswith("/") else p + "/" for p in (x.strip() for x in raw.split(",")) if p]


def _check_release(name: str) -> None:
    if not isinstance(name, str) or not RELEASE_NAME.fullmatch(name):
        raise ValueError(f"release name {name!r} is not a valid Helm release name")


def _check_chart(chart: str) -> None:
    sources = chart_sources()
    if not sources:
        raise ValueError("upgrades are off: this tool server has no MCP_CHART_SOURCES")
    if not isinstance(chart, str) or not CHART_REF.fullmatch(chart) or ".." in chart:
        raise ValueError(f"chart {chart!r} is not a chart reference")
    if not any(chart.startswith(p) and len(chart) > len(p) for p in sources):
        raise ValueError(f"chart {chart!r} is not from an allowed source ({', '.join(sources)})")


def _set_value(value: str) -> str:
    """A `--set` value taken literally: Helm splits on "," (a second key) and
    reads "{...}" as a list; a backslash escapes either. Numbers, booleans and
    null keep their type, as with a plain --set."""
    if not isinstance(value, str) or any(c in value for c in "\n\r\0"):
        raise ValueError("set_values values must be single-line strings")
    return re.sub(r"([\\,{}])", r"\\\1", value)

mcp = MCPServer("helm", instructions="Inspect, upgrade and roll back Helm releases.")


async def _helm(*args: str) -> dict:
    return await run_cli(HELM, *args)


@mcp.tool(annotations=READ)
async def list_releases(namespace: str) -> dict:
    """List the Helm releases in a namespace with chart, revision and status."""
    _check_namespace(namespace)
    return await _helm("list", "--all", "-n", namespace, "-o", "json")


@mcp.tool(annotations=READ)
async def release_status(name: str, namespace: str) -> dict:
    """Status of one release: revision, state, description and notes."""
    _check_namespace(namespace)
    _check_release(name)
    res = await _helm("status", "-n", namespace, "-o", "json", "--", name)
    if res.get("ok") and isinstance(res["result"], dict):
        # The rendered manifest and chart files are large and not needed to
        # judge the state; keep the answer small for the model.
        r = res["result"]
        res["result"] = {
            "name": r.get("name"),
            "namespace": r.get("namespace"),
            "version": r.get("version"),
            "info": {k: r.get("info", {}).get(k) for k in ("status", "description", "last_deployed", "notes")},
            "chart": (r.get("chart") or {}).get("metadata"),
        }
    return res


@mcp.tool(annotations=READ)
async def release_history(name: str, namespace: str) -> dict:
    """Revision history of a release (revision, status, chart, description)."""
    _check_namespace(namespace)
    _check_release(name)
    res = await _helm("history", "-n", namespace, "--max", "20", "-o", "json", "--", name)
    if res.get("ok") and isinstance(res["result"], list):
        # A failed revision's description holds the whole rejected manifest;
        # keep its head and its tail (where the API server's reason is).
        for rev in res["result"]:
            desc = rev.get("description") or ""
            if len(desc) > 800:
                rev["description"] = desc[:300] + " … " + desc[-500:]
    return res


@mcp.tool(annotations=READ)
async def release_values(name: str, namespace: str, revision: int = 0) -> dict:
    """User-supplied values of a release; revision 0 means the current one.
    Use it to back up values before an upgrade."""
    _check_namespace(namespace)
    _check_release(name)
    args = ["get", "values", "-n", namespace, "-o", "json"]
    if revision > 0:
        args += ["--revision", str(int(revision))]
    return await _helm(*args, "--", name)


@mcp.tool(annotations=WRITE)
async def upgrade_release(
    name: str,
    chart: str,
    namespace: str,
    version: str = "",
    set_values: dict[str, str] | None = None,
    dry_run: bool = True,
) -> dict:
    """Upgrade a release, keeping its current values (--reuse-values).
    dry_run defaults to true: show the result first, run for real only after
    the user agreed. set_values maps keys to values like `--set key=value`."""
    _check_namespace(namespace)
    _check_release(name)
    _check_chart(chart)
    args = ["upgrade", "-n", namespace, "--reuse-values", "-o", "json"]
    if version:
        if not isinstance(version, str) or not VERSION.fullmatch(version):
            raise ValueError(f"version {version!r} is not a chart version like 1.2.3")
        args += ["--version", version]
    for key, value in (set_values or {}).items():
        if not isinstance(key, str) or not VALUE_KEY.fullmatch(key):
            raise ValueError(f"set_values key {key!r} is not a values path like image.tag")
        args += ["--set", f"{key}={_set_value(value)}"]
    if dry_run:
        args.append("--dry-run")
    # `--` ends the flags: name and chart are positional, whatever they hold.
    res = await _helm(*args, "--", name, chart)
    if res.get("ok") and isinstance(res["result"], dict):
        r = res["result"]
        res["result"] = {"version": r.get("version"), "info": (r.get("info") or {}).get("status"), "dry_run": dry_run}
    return res


@mcp.tool(annotations=WRITE)
async def rollback_release(name: str, namespace: str, revision: int, dry_run: bool = True) -> dict:
    """Roll a release back to an earlier revision. dry_run defaults to true."""
    _check_namespace(namespace)
    _check_release(name)
    if not isinstance(revision, int) or isinstance(revision, bool) or revision < 1:
        raise ValueError("revision must be a positive number")
    args = ["rollback", "-n", namespace]
    if dry_run:
        args.append("--dry-run")
    return await _helm(*args, "--", name, str(revision))


if __name__ == "__main__":
    serve(mcp, default_port=9000)

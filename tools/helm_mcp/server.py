"""Helm tools as an MCP server: inspect, upgrade and roll back releases.

    python -m tools.helm_mcp.server        # MCP_PORT default 9000

Runs `helm` with this process's Kubernetes credentials (its ServiceAccount);
see tools/common.py for what every tool server here shares.
HELM_BIN: helm binary (default "helm").
"""

import os

from mcp.server.mcpserver import MCPServer

from tools.common import READ, WRITE, check_namespace as _check_namespace, run_cli, serve

HELM = os.environ.get("HELM_BIN", "helm")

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
    res = await _helm("status", name, "-n", namespace, "-o", "json")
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
    res = await _helm("history", name, "-n", namespace, "--max", "20", "-o", "json")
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
    args = ["get", "values", name, "-n", namespace, "-o", "json"]
    if revision > 0:
        args += ["--revision", str(revision)]
    return await _helm(*args)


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
    args = ["upgrade", name, chart, "-n", namespace, "--reuse-values", "-o", "json"]
    if version:
        args += ["--version", version]
    for key, value in (set_values or {}).items():
        args += ["--set", f"{key}={value}"]
    if dry_run:
        args.append("--dry-run")
    res = await _helm(*args)
    if res.get("ok") and isinstance(res["result"], dict):
        r = res["result"]
        res["result"] = {"version": r.get("version"), "info": (r.get("info") or {}).get("status"), "dry_run": dry_run}
    return res


@mcp.tool(annotations=WRITE)
async def rollback_release(name: str, namespace: str, revision: int, dry_run: bool = True) -> dict:
    """Roll a release back to an earlier revision. dry_run defaults to true."""
    _check_namespace(namespace)
    args = ["rollback", name, str(revision), "-n", namespace]
    if dry_run:
        args.append("--dry-run")
    return await _helm(*args)


if __name__ == "__main__":
    serve(mcp, default_port=9000)

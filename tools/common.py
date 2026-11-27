"""Shared plumbing for the example MCP tool servers.

Every tool server here:
- runs a CLI (`helm`, `kubectl`) with its own Kubernetes credentials, so the
  agent never holds cluster rights;
- serves stateless Streamable HTTP with plain JSON answers, so any replica
  answers any call (the gateway is sessionless toward its clients);
- marks every tool with MCP annotations (read-only or destructive), which the
  agent template turns into "confirm before running";
- refuses namespaces outside MCP_NAMESPACES;
- checks every value it puts on a command line: the arguments come from a
  model, which a prompt injection can steer, so a name that looks like a flag
  (`--post-renderer=...`, `--kubeconfig=...`) must never reach the CLI as one.

Environment: MCP_HOST / MCP_PORT (bind address), MCP_NAMESPACES (comma-separated;
empty = any namespace the ServiceAccount can reach).
"""

from __future__ import annotations

import asyncio
import json
import os
import re

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

READ = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True)
WRITE = ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=False)
MAX_OUTPUT = 16_000

NAMESPACES = {n.strip() for n in os.environ.get("MCP_NAMESPACES", "").split(",") if n.strip()}


class Refused(ToolError, ValueError):
    """An argument this server will not run. A ToolError, so the model reads
    the reason; the SDK reports any other exception as a crash, without it."""


# Kubernetes object names: a DNS label (namespaces) or a DNS subdomain (most
# objects). Neither can start with "-", so a valid name is never a flag.
DNS_LABEL = re.compile(r"^[a-z0-9]([-a-z0-9]{0,61}[a-z0-9])?$")
DNS_SUBDOMAIN = re.compile(r"^(?=.{1,253}$)[a-z0-9]([-a-z0-9]*[a-z0-9])?(\.[a-z0-9]([-a-z0-9]*[a-z0-9])?)*$")


def check_name(value: str, what: str, pattern: re.Pattern = DNS_SUBDOMAIN) -> None:
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise Refused(f"{what} {value!r} is not a valid Kubernetes name")


def check_namespace(namespace: str) -> None:
    if not namespace:
        raise Refused("namespace is required")
    check_name(namespace, "namespace", DNS_LABEL)
    if NAMESPACES and namespace not in NAMESPACES:
        raise Refused(f"namespace {namespace!r} is not served by this tool server")


async def run_cli(binary: str, *args: str, parse_json: bool = True) -> dict:
    """Run a CLI; `{ok, result}` with parsed JSON when it is JSON, or `{ok: false, error}`."""
    proc = await asyncio.create_subprocess_exec(
        binary, *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
    )
    out, err = await proc.communicate()
    if proc.returncode != 0:
        return {"ok": False, "error": err.decode(errors="replace")[-MAX_OUTPUT:]}
    text = out.decode(errors="replace")
    if parse_json:
        try:
            return {"ok": True, "result": json.loads(text)}
        except json.JSONDecodeError:
            pass
    return {"ok": True, "result": text[-MAX_OUTPUT:]}


def serve(server: MCPServer, default_port: int) -> None:
    server.run(
        transport="streamable-http",
        host=os.environ.get("MCP_HOST", "0.0.0.0"),
        port=int(os.environ.get("MCP_PORT", str(default_port))),
        stateless_http=True,
        json_response=True,
    )

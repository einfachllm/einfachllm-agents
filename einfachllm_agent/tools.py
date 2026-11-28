"""Tools from the gateway's `/mcp`, with one confirmation rule for every agent.

The rule reads the MCP tool annotations the gateway lists, so the decision
"does a human have to say yes?" is made where the tool is defined (the tool
server) or reviewed (the gateway's tool catalog, where an admin can mark a tool
high risk: it is then listed with destructiveHint=true). The agent code does
not keep its own list of dangerous tools.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from google.adk.tools.mcp_tool import McpToolset, StreamableHTTPConnectionParams

from .gateway import Gateway


def _hint(annotations: Any, wire_name: str, py_name: str) -> Any:
    """An annotation in any shape: a dict with the wire name (`readOnlyHint`),
    an mcp 1.x model (camelCase attribute) or an mcp 2.x model (snake_case)."""
    if annotations is None:
        return None
    if isinstance(annotations, dict):
        return annotations.get(wire_name, annotations.get(py_name))
    value = getattr(annotations, py_name, None)
    return value if value is not None else getattr(annotations, wire_name, None)


def needs_confirmation(annotations: Any, args: dict[str, Any]) -> bool:
    """A human confirms every call that may change something.

    - readOnlyHint=true: never.
    - destructiveHint=false (an additive write): never.
    - anything else, including a tool without annotations: yes, unless the
      call is a dry run (`dry_run` true), which by contract changes nothing.
    """
    read_only = _hint(annotations, "readOnlyHint", "read_only_hint")
    destructive = _hint(annotations, "destructiveHint", "destructive_hint")
    if read_only is True or destructive is False:
        return False
    dry_run = args.get("dry_run", False)
    return not (dry_run is True or str(dry_run).lower() == "true")


class GatewayToolset(McpToolset):
    """The `/mcp` tools of the given servers, authenticated as the agent."""

    def __init__(self, gateway: Gateway, servers: Iterable[str]):
        self._prefixes = tuple(f"{s}__" for s in servers)
        super().__init__(
            connection_params=StreamableHTTPConnectionParams(url=f"{gateway.settings.url}/mcp", timeout=30.0),
            header_provider=gateway.headers,
            # The key may reach more servers; this agent uses only its own.
            tool_filter=lambda tool, readonly_context=None: tool.name.startswith(self._prefixes),
        )

    async def get_tools(self, readonly_context=None):
        tools = await super().get_tools(readonly_context)
        for tool in tools:
            annotations = getattr(tool.raw_mcp_tool, "annotations", None)
            # ADK calls this with the call's arguments before running the tool;
            # True pauses the run and asks the user (INPUT_REQUIRED over A2A).
            tool._require_confirmation = (  # noqa: SLF001 - per-tool policy
                lambda _einfachllm_annotations=annotations, **args: needs_confirmation(_einfachllm_annotations, args)
            )
        return tools

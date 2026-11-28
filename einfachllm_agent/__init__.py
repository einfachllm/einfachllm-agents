"""A small template for ADK agents that run behind einfachllm.

An agent is a module with `root_agent = build_agent(...)`; everything about
the gateway (credential, model, tools, run correlation, confirmations, A2A
serving) lives here, so every agent behaves the same way.
"""

import os

# LiteLLM fetches a model price list from GitHub on first use: an outside
# call from every agent (blocked by the agents' egress policy, where it then
# retries for seconds). Prices are the gateway's business; use the bundled list.
os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")

from .agent import BASE_RULES, build_agent  # noqa: E402
from .delegation import Delegation, DelegationError, DelegationSettings, on_behalf_of  # noqa: E402
from .gateway import Gateway, GatewaySettings  # noqa: E402
from .tools import GatewayToolset, needs_confirmation  # noqa: E402

__all__ = [
    "BASE_RULES", "Delegation", "DelegationError", "DelegationSettings", "Gateway", "GatewaySettings",
    "GatewayToolset", "build_agent", "needs_confirmation", "on_behalf_of",
]

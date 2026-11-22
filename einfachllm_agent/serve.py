"""Serve the agent named by AGENT_MODULE over A2A, for `upstreams.a2a`.

    AGENT_MODULE=agents.helm_agent uvicorn einfachllm_agent.serve:app --port 8080

A2A_PUBLIC_HOST / A2A_PUBLIC_PORT are what the card advertises; the gateway
rewrites the card for its callers, so this only has to be the address the
gateway itself reaches. The endpoint has no auth of its own: let only the
gateway reach it (NetworkPolicy).
"""

import os

from google.adk.a2a.utils.agent_to_a2a import to_a2a

from .loader import load_agent

app = to_a2a(
    load_agent(),
    host=os.environ.get("A2A_PUBLIC_HOST", "localhost"),
    port=int(os.environ.get("A2A_PUBLIC_PORT", "8080")),
)

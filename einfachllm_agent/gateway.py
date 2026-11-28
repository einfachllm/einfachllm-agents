"""Everything an agent needs to talk to einfachllm, and nothing else.

Configuration comes from the environment, so one image serves every agent and
the platform (Helm chart, operator, template) sets it per deployment:

  EINFACHLLM_URL          gateway base URL, e.g. http://einfachllm.einfachllm.svc:8000
  EINFACHLLM_MODEL        model or alias name in the gateway
  EINFACHLLM_API_KEY      the agent's own key (ein_...), or
  EINFACHLLM_TOKEN_FILE   a projected ServiceAccount token (workload identity)
  AGENT_TAG               log label for the agent software (default: agent name)

Acting on behalf of a person (AGENT_DELEGATION and DELEGATION_*): see delegation.py.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field

import httpx

from google.adk.agents.callback_context import CallbackContext
from google.adk.agents.readonly_context import ReadonlyContext
from google.adk.models.lite_llm import LiteLlm
from google.adk.models.llm_request import LlmRequest
from google.genai import types

from .chain import HEADER as CHAIN_HEADER, current_chain
from .delegation import Delegation, default_delegation


@dataclass(frozen=True)
class GatewaySettings:
    url: str = field(default_factory=lambda: os.environ.get("EINFACHLLM_URL", "http://127.0.0.1:8000").rstrip("/"))
    model: str = field(default_factory=lambda: os.environ.get("EINFACHLLM_MODEL", "gpt-eu"))
    api_key: str | None = field(default_factory=lambda: os.environ.get("EINFACHLLM_API_KEY"))
    token_file: str | None = field(default_factory=lambda: os.environ.get("EINFACHLLM_TOKEN_FILE"))

    def credential(self) -> str:
        """Read per request: the kubelet rewrites a token file before it expires."""
        if self.token_file:
            with open(self.token_file, encoding="utf-8") as f:
                return f.read().strip()
        if not self.api_key:
            raise RuntimeError("set EINFACHLLM_API_KEY or EINFACHLLM_TOKEN_FILE")
        return self.api_key


def _session_id(ctx: ReadonlyContext | None) -> str | None:
    try:
        return ctx.session.id if ctx is not None else None
    except AttributeError:
        return None


class Gateway:
    """Builds the model and the per-request headers for one agent."""

    def __init__(self, agent_tag: str, settings: GatewaySettings | None = None, delegation: Delegation | None = None):
        self.settings = settings or GatewaySettings()
        self.agent_tag = os.environ.get("AGENT_TAG", agent_tag)
        self.delegation = delegation or default_delegation()

    async def headers(self, ctx: ReadonlyContext | None) -> dict[str, str]:
        # The credentials are the only security inputs: the agent's own in
        # Authorization and, when it serves a person, the person's exchanged
        # token, or, when another agent called it through the gateway, the
        # chain handle (which already carries that person; the gateway refuses
        # both on one call). Agent and session are log tags for run
        # correlation in the gateway's usage views, never a scope.
        headers = {
            "Authorization": f"Bearer {self.settings.credential()}",
            "X-EinfachLLM-Agent": self.agent_tag,
        }
        chain = current_chain()
        if chain:
            headers[CHAIN_HEADER] = chain
        else:
            headers.update(await self.delegation.header())
        session = _session_id(ctx)
        if session:
            headers["X-EinfachLLM-Session"] = session
        return headers

    async def check_access(self) -> int:
        """Ask the gateway whether the current request may proceed: the HTTP
        status of `GET /v1/models` with this request's headers (200, or 401 /
        403 when the agent or the person it serves is refused)."""
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.get(f"{self.settings.url}/v1/models", headers=await self.headers(None))
        return resp.status_code

    def model(self) -> LiteLlm:
        # The api_key is a placeholder; the real credential goes into the
        # Authorization header per call (before_model_callback), so a rotated
        # workload token is picked up without a restart.
        return LiteLlm(
            model=f"openai/{self.settings.model}",
            api_base=f"{self.settings.url}/v1",
            api_key="set-per-request",
        )

    async def before_model_callback(self, callback_context: CallbackContext, llm_request: LlmRequest):
        opts = llm_request.config.http_options or types.HttpOptions()
        opts.headers = {**(opts.headers or {}), **await self.headers(callback_context)}
        llm_request.config.http_options = opts
        return None

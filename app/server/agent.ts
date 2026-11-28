// The A2A client toward the one agent this app serves.
//
// Every call carries the signed-in person's access token as
// `Authorization: Bearer`; the agent exchanges it at the IdP and asks the
// gateway whether this person may use it (einfachllm_agent.delegation). The
// token goes only to the agent's own origin: a card that advertises another
// host is refused, so a changed card cannot send people's tokens elsewhere.

import { AsyncLocalStorage } from "node:async_hooks";
import { ClientFactory, ClientFactoryOptions, DefaultAgentCardResolver, JsonRpcTransportFactory } from "@a2a-js/sdk/client";
import type { Client } from "@a2a-js/sdk/client";
import type { AgentCard, Message, StreamResponse } from "@a2a-js/sdk";

/** The agent refused the request before running it (401 bad token, 403 not allowed). */
export class AgentRefused extends Error {
  readonly status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

export interface AgentInfo {
  name: string;
  description: string;
}

export interface AgentClient {
  info(): Promise<AgentInfo>;
  stream(accessToken: string, message: Message, signal: AbortSignal): AsyncGenerator<StreamResponse>;
}

const callToken = new AsyncLocalStorage<string>();

export function a2aAgent(agentUrl: URL, fetchImpl: typeof fetch = fetch): AgentClient {
  const origin = agentUrl.origin;

  // The card is public; only calls to the agent's origin get the token.
  const authFetch: typeof fetch = async (input, init) => {
    const target = new URL(input instanceof Request ? input.url : String(input));
    const headers = new Headers(init?.headers ?? (input instanceof Request ? input.headers : undefined));
    const token = callToken.getStore();
    if (token !== undefined) {
      if (target.origin !== origin) throw new AgentRefused(502, `refusing to send a person's token to ${target.origin}`);
      headers.set("authorization", `Bearer ${token}`);
    }
    const res = await fetchImpl(input, { ...init, headers });
    if (res.status === 401 || res.status === 403) {
      // The delegation middleware answers {"error": "..."} before the A2A layer.
      let message = res.status === 401 ? "the agent refused the sign-in" : "you may not use this agent";
      try {
        const body = (await res.clone().json()) as { error?: unknown };
        if (typeof body.error === "string") message = body.error;
      } catch {
        // not JSON: keep the default message
      }
      throw new AgentRefused(res.status, message);
    }
    return res;
  };

  let client: Promise<Client> | undefined;
  let card: AgentCard | undefined;

  async function connect(): Promise<Client> {
    const factory = new ClientFactory(
      ClientFactoryOptions.createFrom(ClientFactoryOptions.default, {
        transports: [new JsonRpcTransportFactory({ fetchImpl: authFetch })],
        preferredTransports: ["JSONRPC"],
        cardResolver: new DefaultAgentCardResolver({ fetchImpl: authFetch }),
      }),
    );
    const c = await factory.createFromUrl(agentUrl.href);
    card = await c.getAgentCard();
    for (const intf of card.supportedInterfaces) {
      if (new URL(intf.url).origin !== origin) {
        throw new Error(`the agent card advertises ${intf.url}, outside AGENT_URL ${origin}`);
      }
    }
    return c;
  }

  function get(): Promise<Client> {
    if (!client) {
      client = connect();
      // An agent that was not up yet is tried again on the next request.
      client.catch(() => {
        client = undefined;
      });
    }
    return client;
  }

  return {
    async info() {
      await get();
      return { name: card?.name ?? "agent", description: card?.description ?? "" };
    },

    async *stream(accessToken, message, signal) {
      const c = await get();
      // The token is bound to this call chain only; concurrent calls of other
      // people run in their own async contexts.
      const it = callToken.run(accessToken, () =>
        c.sendMessageStream(
          { tenant: "", message, configuration: undefined, metadata: undefined },
          { signal },
        ),
      );
      while (true) {
        const next = await callToken.run(accessToken, () => it.next());
        if (next.done) return;
        yield next.value;
      }
    },
  };
}

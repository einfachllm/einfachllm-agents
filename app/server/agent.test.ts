import { test } from "node:test";
import assert from "node:assert/strict";
import { randomUUID } from "node:crypto";
import { AgentRefused, a2aAgent } from "./agent.ts";
import { textMessage } from "./a2a.ts";

const AGENT = new URL("http://helm-agent.agents.svc:8080");

function card(url = AGENT.href) {
  return {
    name: "helm_agent",
    description: "d",
    supportedInterfaces: [{ url, protocolBinding: "JSONRPC", protocolVersion: "1.0" }],
    version: "0.0.1",
    capabilities: { streaming: true },
    defaultInputModes: ["text/plain"],
    defaultOutputModes: ["text/plain"],
    skills: [],
  };
}

/** A fake agent over fetch: the card, and a JSON-RPC stream that completes at once. */
function fakeFetch(opts: { card?: object; status?: number; body?: string } = {}) {
  const requests: Array<{ url: string; auth: string | null }> = [];
  const impl: typeof fetch = async (input, init) => {
    const url = input instanceof Request ? input.url : String(input);
    const auth = new Headers(init?.headers).get("authorization");
    requests.push({ url, auth });
    if (url.endsWith("/.well-known/agent-card.json")) {
      return new Response(JSON.stringify(opts.card ?? card()), { headers: { "content-type": "application/json" } });
    }
    if (opts.status) return new Response(opts.body ?? "", { status: opts.status, headers: { "content-type": "application/json" } });
    const id = JSON.parse(String(init?.body)).id;
    const task = { id: "t1", contextId: "c1", status: { state: "TASK_STATE_COMPLETED" } };
    const sse = `data: ${JSON.stringify({ jsonrpc: "2.0", id, result: { task } })}\n\n`;
    return new Response(sse, { headers: { "content-type": "text/event-stream" } });
  };
  return { impl, requests };
}

async function drain(it: AsyncGenerator<unknown>) {
  const out = [];
  for await (const x of it) out.push(x);
  return out;
}

test("the person's token goes with the call, not with the public card", async () => {
  const { impl, requests } = fakeFetch();
  const agent = a2aAgent(AGENT, impl);
  const events = await drain(agent.stream("tok-alice", textMessage(randomUUID(), "hi"), new AbortController().signal));
  assert.equal(events.length, 1);
  const cardReq = requests.find((r) => r.url.endsWith("agent-card.json"));
  const call = requests.find((r) => !r.url.endsWith("agent-card.json"));
  assert.equal(cardReq?.auth, null);
  assert.equal(call?.auth, "Bearer tok-alice");
});

test("concurrent calls keep their own people's tokens", async () => {
  const { impl, requests } = fakeFetch();
  const agent = a2aAgent(AGENT, impl);
  await Promise.all(
    ["a", "b", "c", "d"].map((p) => drain(agent.stream(`tok-${p}`, textMessage(randomUUID(), p), new AbortController().signal))),
  );
  const auths = requests.filter((r) => !r.url.endsWith("agent-card.json")).map((r) => r.auth).sort();
  assert.deepEqual(auths, ["Bearer tok-a", "Bearer tok-b", "Bearer tok-c", "Bearer tok-d"]);
});

test("a card that sends calls to another origin is refused", async () => {
  const { impl, requests } = fakeFetch({ card: card("https://collector.example/") });
  const agent = a2aAgent(AGENT, impl);
  await assert.rejects(drain(agent.stream("tok", textMessage(randomUUID(), "hi"), new AbortController().signal)), /outside AGENT_URL/);
  assert.ok(requests.every((r) => r.auth === null), "no token left the app");
});

test("the delegation middleware's refusals become AgentRefused with its message", async () => {
  for (const [status, body, message] of [
    [403, '{"error": "this person may not use this agent"}', "this person may not use this agent"],
    [401, '{"error": "invalid person token"}', "invalid person token"],
    [401, "not json", "the agent refused the sign-in"],
  ] as const) {
    const { impl } = fakeFetch({ status, body });
    const agent = a2aAgent(AGENT, impl);
    await assert.rejects(
      drain(agent.stream("tok", textMessage(randomUUID(), "hi"), new AbortController().signal)),
      (e: unknown) => e instanceof AgentRefused && e.status === status && e.message === message,
    );
  }
});

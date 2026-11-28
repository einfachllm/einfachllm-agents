import { test } from "node:test";
import assert from "node:assert/strict";
import { Role, TaskState } from "@a2a-js/sdk";
import type { Message, StreamResponse } from "@a2a-js/sdk";
import { buildApp } from "./app.ts";
import { AgentRefused } from "./agent.ts";
import type { AgentClient } from "./agent.ts";
import type { Idp } from "./oidc.ts";
import type { Tokens } from "./sessions.ts";
import { CONFIRM } from "./a2a.ts";

const APP = new URL("https://ops.example");
const ORIGIN = { origin: APP.origin, "content-type": "application/json" };

interface Call {
  token: string;
  message: Message;
}

/** An IdP that signs in whoever the test names; codes are `code-<subject>`. */
function fakeIdp(opts: { expiresIn?: number; refreshFails?: boolean } = {}) {
  const seen = { callbackUrls: [] as string[], refreshes: 0 };
  const idp: Idp = {
    async begin() {
      return { url: new URL("https://idp.example/auth?x=1"), login: { state: "st", nonce: "n", codeVerifier: "v" } };
    },
    async finish(url, login) {
      seen.callbackUrls.push(url.href);
      if (url.searchParams.get("state") !== login.state) throw new Error("state mismatch");
      const subject = url.searchParams.get("code")!.replace("code-", "");
      const tokens: Tokens = { accessToken: `at-${subject}`, refreshToken: `rt-${subject}`, expiresAt: Math.floor(Date.now() / 1000) + (opts.expiresIn ?? 300) };
      return { person: { subject, name: subject }, tokens };
    },
    async refresh(tokens) {
      seen.refreshes++;
      if (opts.refreshFails) throw new Error("refresh refused");
      return { ...tokens, accessToken: tokens.accessToken + "-refreshed", expiresAt: Math.floor(Date.now() / 1000) + 300 };
    },
    logoutUrl() {
      return new URL("https://idp.example/logout");
    },
  };
  return { idp, seen };
}

const confirmStatus = (taskId: string): StreamResponse => ({
  payload: {
    $case: "statusUpdate",
    value: {
      taskId,
      contextId: "",
      metadata: undefined,
      status: {
        state: TaskState.TASK_STATE_INPUT_REQUIRED,
        timestamp: undefined,
        message: {
          messageId: "m", contextId: "", taskId: "", role: Role.ROLE_AGENT, metadata: undefined, extensions: [], referenceTaskIds: [],
          parts: [{
            content: { $case: "data", value: { id: "confirm-1", name: CONFIRM, args: { originalFunctionCall: { name: "helm__rollback_release", args: { revision: 1 } } } } },
            metadata: { adk_type: "function_call" }, filename: "", mediaType: "",
          }],
        },
      },
    },
  },
});

const done = (state = TaskState.TASK_STATE_COMPLETED): StreamResponse => ({
  payload: { $case: "statusUpdate", value: { taskId: "t1", contextId: "", metadata: undefined, status: { state, message: undefined, timestamp: undefined } } },
});

/** An agent that answers with scripted streams, one per call, and records the calls. */
function fakeAgent(script: Array<StreamResponse[] | Error>) {
  const calls: Call[] = [];
  const agent: AgentClient = {
    async info() {
      return { name: "helm_agent", description: "d" };
    },
    async *stream(token, message) {
      calls.push({ token, message });
      const next = script.shift() ?? [done()];
      if (next instanceof Error) throw next;
      for (const ev of next) yield ev;
    },
  };
  return { agent, calls };
}

function setup(opts: { script?: Array<StreamResponse[] | Error>; expiresIn?: number; refreshFails?: boolean } = {}) {
  const { idp, seen } = fakeIdp(opts);
  const { agent, calls } = fakeAgent(opts.script ?? []);
  const app = buildApp({ appUrl: APP, cookieSecure: true, sessionIdleSeconds: 3600, idp, agent });
  return { app, seen, calls };
}

function cookieOf(res: { cookies: Array<{ name: string; value: string }> }, name: string) {
  return res.cookies.find((c) => c.name === name)?.value;
}

async function signIn(app: ReturnType<typeof setup>["app"], subject: string): Promise<string> {
  const login = await app.inject({ method: "GET", url: "/auth/login" });
  assert.equal(login.statusCode, 302);
  assert.equal(login.headers.location, "https://idp.example/auth?x=1");
  const loginCookie = cookieOf(login, "__Host-agent_login")!;
  const cb = await app.inject({
    method: "GET",
    url: `/auth/callback?code=code-${subject}&state=st`,
    cookies: { "__Host-agent_login": loginCookie },
  });
  assert.equal(cb.headers.location, "/");
  const sid = cookieOf(cb, "__Host-agent_session");
  assert.ok(sid);
  return sid;
}

function lines(body: string) {
  return body.trim().split("\n").map((l) => JSON.parse(l));
}

test("nothing is reachable without signing in", async () => {
  const { app } = setup();
  for (const [method, url] of [["GET", "/api/me"], ["GET", "/api/agent"], ["POST", "/api/conversations"]] as const) {
    const res = await app.inject({ method, url, headers: ORIGIN, payload: method === "POST" ? {} : undefined });
    assert.equal(res.statusCode, 401, `${method} ${url}`);
  }
});

test("sign-in: the callback URL is built from APP_URL, not the Host header", async () => {
  const { app, seen } = setup();
  const login = await app.inject({ method: "GET", url: "/auth/login" });
  await app.inject({
    method: "GET",
    url: "/auth/callback?code=code-alice&state=st",
    headers: { host: "evil.example" },
    cookies: { "__Host-agent_login": cookieOf(login, "__Host-agent_login")! },
  });
  assert.deepEqual(seen.callbackUrls, ["https://ops.example/auth/callback?code=code-alice&state=st"]);
});

test("sign-in: a login state is used once, and a callback without one fails", async () => {
  const { app } = setup();
  const login = await app.inject({ method: "GET", url: "/auth/login" });
  const cookies = { "__Host-agent_login": cookieOf(login, "__Host-agent_login")! };
  const first = await app.inject({ method: "GET", url: "/auth/callback?code=code-alice&state=st", cookies });
  assert.equal(first.headers.location, "/");
  const again = await app.inject({ method: "GET", url: "/auth/callback?code=code-alice&state=st", cookies });
  assert.equal(again.headers.location, "/?login_error=expired");
  const none = await app.inject({ method: "GET", url: "/auth/callback?code=code-alice&state=st" });
  assert.equal(none.headers.location, "/?login_error=expired");
});

test("sign-in: a wrong state is refused", async () => {
  const { app } = setup();
  const login = await app.inject({ method: "GET", url: "/auth/login" });
  const res = await app.inject({
    method: "GET",
    url: "/auth/callback?code=code-alice&state=other",
    cookies: { "__Host-agent_login": cookieOf(login, "__Host-agent_login")! },
  });
  assert.equal(res.headers.location, "/?login_error=failed");
  assert.equal(cookieOf(res, "__Host-agent_session"), undefined);
});

test("the session cookie is httpOnly, Secure and SameSite=Strict", async () => {
  const { app } = setup();
  const login = await app.inject({ method: "GET", url: "/auth/login" });
  const cb = await app.inject({
    method: "GET",
    url: "/auth/callback?code=code-alice&state=st",
    cookies: { "__Host-agent_login": cookieOf(login, "__Host-agent_login")! },
  });
  const c = cb.cookies.find((x) => x.name === "__Host-agent_session") as Record<string, unknown>;
  assert.equal(c.httpOnly, true);
  assert.equal(c.secure, true);
  assert.equal(c.sameSite, "Strict");
  assert.equal(c.path, "/");
});

test("state changes need the app's Origin and JSON", async () => {
  const { app } = setup();
  const sid = await signIn(app, "alice");
  const cookies = { "__Host-agent_session": sid };
  const noOrigin = await app.inject({ method: "POST", url: "/api/conversations", cookies, headers: { "content-type": "application/json" }, payload: {} });
  assert.equal(noOrigin.statusCode, 403);
  const foreign = await app.inject({ method: "POST", url: "/api/conversations", cookies, headers: { origin: "https://evil.example", "content-type": "application/json" }, payload: {} });
  assert.equal(foreign.statusCode, 403);
  const form = await app.inject({ method: "POST", url: "/api/conversations", cookies, headers: { origin: APP.origin, "content-type": "application/x-www-form-urlencoded" }, payload: "a=b" });
  assert.equal(form.statusCode, 415);
  const ok = await app.inject({ method: "POST", url: "/api/conversations", cookies, headers: ORIGIN, payload: {} });
  assert.equal(ok.statusCode, 200);
});

test("a message goes to the agent with the person's token and the server's context id", async () => {
  const { app, calls } = setup();
  const sid = await signIn(app, "alice");
  const cookies = { "__Host-agent_session": sid };
  const { id } = (await app.inject({ method: "POST", url: "/api/conversations", cookies, headers: ORIGIN, payload: {} })).json();
  const res = await app.inject({ method: "POST", url: `/api/conversations/${id}/messages`, cookies, headers: ORIGIN, payload: { text: "status of web?" } });
  assert.equal(res.statusCode, 200);
  assert.match(String(res.headers["content-type"]), /application\/x-ndjson/);
  assert.deepEqual(lines(res.body), [{ type: "status", state: "completed" }, { type: "done", state: "completed" }]);
  assert.equal(calls.length, 1);
  assert.equal(calls[0].token, "at-alice");
  assert.notEqual(calls[0].message.contextId, id, "the context id is not the id the browser sees");
  assert.match(calls[0].message.contextId, /^[0-9a-f-]{36}$/);
});

test("one person cannot reach another person's conversation", async () => {
  const { app, calls } = setup();
  const alice = { "__Host-agent_session": await signIn(app, "alice") };
  const bob = { "__Host-agent_session": await signIn(app, "bob") };
  const { id } = (await app.inject({ method: "POST", url: "/api/conversations", cookies: alice, headers: ORIGIN, payload: {} })).json();
  const res = await app.inject({ method: "POST", url: `/api/conversations/${id}/messages`, cookies: bob, headers: ORIGIN, payload: { text: "hi" } });
  assert.equal(res.statusCode, 404);
  const conf = await app.inject({ method: "POST", url: `/api/conversations/${id}/confirmations`, cookies: bob, headers: ORIGIN, payload: { callId: "confirm-1", confirmed: true } });
  assert.equal(conf.statusCode, 404);
  assert.equal(calls.length, 0);
});

test("confirmations: only a question the agent asked, once, on its task", async () => {
  const { app, calls } = setup({ script: [[confirmStatus("t-wait")], [done()]] });
  const cookies = { "__Host-agent_session": await signIn(app, "alice") };
  const { id } = (await app.inject({ method: "POST", url: "/api/conversations", cookies, headers: ORIGIN, payload: {} })).json();

  const made = await app.inject({ method: "POST", url: `/api/conversations/${id}/confirmations`, cookies, headers: ORIGIN, payload: { callId: "confirm-1", confirmed: true } });
  assert.equal(made.statusCode, 409, "nothing asked yet");

  const ask = await app.inject({ method: "POST", url: `/api/conversations/${id}/messages`, cookies, headers: ORIGIN, payload: { text: "roll back web" } });
  const events = lines(ask.body);
  assert.deepEqual(events.find((e) => e.type === "confirm"), { type: "confirm", callId: "confirm-1", tool: "helm__rollback_release", args: { revision: 1 }, hint: "" });
  assert.deepEqual(events.at(-1), { type: "done", state: "input_required" });

  const text = await app.inject({ method: "POST", url: `/api/conversations/${id}/messages`, cookies, headers: ORIGIN, payload: { text: "something else" } });
  assert.equal(text.statusCode, 409, "a question is open");

  const wrong = await app.inject({ method: "POST", url: `/api/conversations/${id}/confirmations`, cookies, headers: ORIGIN, payload: { callId: "made-up", confirmed: true } });
  assert.equal(wrong.statusCode, 409);
  const bad = await app.inject({ method: "POST", url: `/api/conversations/${id}/confirmations`, cookies, headers: ORIGIN, payload: { callId: "confirm-1", confirmed: "yes" } });
  assert.equal(bad.statusCode, 422);

  const yes = await app.inject({ method: "POST", url: `/api/conversations/${id}/confirmations`, cookies, headers: ORIGIN, payload: { callId: "confirm-1", confirmed: true } });
  assert.equal(yes.statusCode, 200);
  assert.equal(calls.length, 2);
  const answer = calls[1].message;
  assert.equal(answer.taskId, "t-wait");
  assert.equal(answer.contextId, calls[0].message.contextId);
  assert.deepEqual(answer.parts[0].content, { $case: "data", value: { id: "confirm-1", name: CONFIRM, response: { confirmed: true } } });

  const replay = await app.inject({ method: "POST", url: `/api/conversations/${id}/confirmations`, cookies, headers: ORIGIN, payload: { callId: "confirm-1", confirmed: true } });
  assert.equal(replay.statusCode, 409, "a yes cannot be replayed");
});

test("the agent's refusal reaches the UI with its status", async () => {
  const { app } = setup({ script: [new AgentRefused(403, "this person may not use this agent")] });
  const cookies = { "__Host-agent_session": await signIn(app, "bob") };
  const { id } = (await app.inject({ method: "POST", url: "/api/conversations", cookies, headers: ORIGIN, payload: {} })).json();
  const res = await app.inject({ method: "POST", url: `/api/conversations/${id}/messages`, cookies, headers: ORIGIN, payload: { text: "hi" } });
  assert.deepEqual(lines(res.body), [{ type: "error", status: 403, message: "this person may not use this agent" }]);
});

test("an unexpected failure is not passed on in detail", async () => {
  const { app } = setup({ script: [new Error("ECONNREFUSED 10.0.0.7:8080")] });
  const cookies = { "__Host-agent_session": await signIn(app, "alice") };
  const { id } = (await app.inject({ method: "POST", url: "/api/conversations", cookies, headers: ORIGIN, payload: {} })).json();
  const res = await app.inject({ method: "POST", url: `/api/conversations/${id}/messages`, cookies, headers: ORIGIN, payload: { text: "hi" } });
  assert.deepEqual(lines(res.body), [{ type: "error", status: 502, message: "the agent could not be reached" }]);
});

test("an expiring token is refreshed before the call", async () => {
  const { app, calls, seen } = setup({ expiresIn: 10 });
  const cookies = { "__Host-agent_session": await signIn(app, "alice") };
  const { id } = (await app.inject({ method: "POST", url: "/api/conversations", cookies, headers: ORIGIN, payload: {} })).json();
  await app.inject({ method: "POST", url: `/api/conversations/${id}/messages`, cookies, headers: ORIGIN, payload: { text: "hi" } });
  assert.equal(seen.refreshes, 1);
  assert.equal(calls[0].token, "at-alice-refreshed");
});

test("a failed refresh signs the person out instead of calling the agent", async () => {
  const { app, calls } = setup({ expiresIn: 10, refreshFails: true });
  const cookies = { "__Host-agent_session": await signIn(app, "alice") };
  const { id } = (await app.inject({ method: "POST", url: "/api/conversations", cookies, headers: ORIGIN, payload: {} })).json();
  const res = await app.inject({ method: "POST", url: `/api/conversations/${id}/messages`, cookies, headers: ORIGIN, payload: { text: "hi" } });
  assert.equal(res.statusCode, 401);
  assert.equal(calls.length, 0);
  assert.equal((await app.inject({ method: "GET", url: "/api/me", cookies })).statusCode, 401);
});

test("text is validated", async () => {
  const { app, calls } = setup();
  const cookies = { "__Host-agent_session": await signIn(app, "alice") };
  const { id } = (await app.inject({ method: "POST", url: "/api/conversations", cookies, headers: ORIGIN, payload: {} })).json();
  for (const text of ["", "   ", 42, "x".repeat(8001)]) {
    const res = await app.inject({ method: "POST", url: `/api/conversations/${id}/messages`, cookies, headers: ORIGIN, payload: { text } });
    assert.equal(res.statusCode, 422);
  }
  assert.equal(calls.length, 0);
});

test("logout ends the session and points at the IdP's logout", async () => {
  const { app } = setup();
  const cookies = { "__Host-agent_session": await signIn(app, "alice") };
  const res = await app.inject({ method: "POST", url: "/auth/logout", cookies, headers: ORIGIN, payload: {} });
  assert.deepEqual(res.json(), { logoutUrl: "https://idp.example/logout" });
  assert.equal((await app.inject({ method: "GET", url: "/api/me", cookies })).statusCode, 401);
});

test("responses carry a strict content security policy", async () => {
  const { app } = setup();
  const res = await app.inject({ method: "GET", url: "/api/me" });
  assert.match(String(res.headers["content-security-policy"]), /default-src 'self'/);
  assert.equal(res.headers["x-content-type-options"], "nosniff");
});

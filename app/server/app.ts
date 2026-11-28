// The HTTP surface: sign-in, the conversation API the web UI calls, and the
// built UI itself. Nothing here decides what a person may do; the agent and
// the einfachllm gateway do, from the person's own token.

import { existsSync } from "node:fs";
import Fastify from "fastify";
import type { FastifyInstance, FastifyReply, FastifyRequest } from "fastify";
import cookie from "@fastify/cookie";
import fastifyStatic from "@fastify/static";
import { StreamReader, confirmationMessage, textMessage } from "./a2a.ts";
import type { UiEvent } from "./a2a.ts";
import { AgentRefused } from "./agent.ts";
import type { AgentClient } from "./agent.ts";
import type { Idp } from "./oidc.ts";
import { SessionStore } from "./sessions.ts";
import type { Conversation, Session } from "./sessions.ts";
import type { Message } from "@a2a-js/sdk";

export interface AppOptions {
  appUrl: URL;
  cookieSecure: boolean;
  sessionIdleSeconds: number;
  staticDir?: string;
  idp: Idp;
  agent: AgentClient;
  logger?: boolean;
  now?: () => number;
}

const MAX_TEXT = 8000;
const REFRESH_MARGIN_S = 60;

function problem(reply: FastifyReply, status: number, message: string) {
  return reply.code(status).send({ error: message });
}

export function buildApp(opts: AppOptions): FastifyInstance {
  const app = Fastify({
    bodyLimit: 64 * 1024,
    logger: opts.logger
      ? {
          serializers: {
            // The callback's query holds the authorization code: log paths only.
            req: (req) => ({ method: req.method, path: req.url.split("?")[0] }),
          },
        }
      : false,
  });
  const store = new SessionStore(opts.sessionIdleSeconds, opts.now);
  const secure = opts.cookieSecure;
  // __Host- cookies need Secure; plain http (local development) cannot have them.
  const SESSION = secure ? "__Host-agent_session" : "agent_session";
  const LOGIN = secure ? "__Host-agent_login" : "agent_login";
  const origin = opts.appUrl.origin;

  app.register(cookie);

  app.addHook("onSend", async (_req, reply, payload) => {
    reply.header("content-security-policy", "default-src 'self'; img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'; form-action 'self'");
    reply.header("x-content-type-options", "nosniff");
    reply.header("referrer-policy", "no-referrer");
    reply.header("cache-control", reply.getHeader("cache-control") ?? "no-store");
    return payload;
  });

  // Every state change is a JSON POST from the app's own origin: a cross-site
  // form cannot send JSON, and a cross-site fetch carries a foreign Origin.
  app.addHook("preHandler", async (req, reply) => {
    if (req.method !== "POST") return;
    if (req.headers.origin !== origin) return problem(reply, 403, "cross-origin request refused");
    if (!String(req.headers["content-type"] ?? "").startsWith("application/json")) {
      return problem(reply, 415, "send JSON");
    }
  });

  function session(req: FastifyRequest): Session | undefined {
    return store.get(req.cookies[SESSION]);
  }

  /** The person's access token, refreshed when it is about to expire. */
  async function accessToken(s: Session): Promise<string | undefined> {
    const now = Math.floor((opts.now ?? Date.now)() / 1000);
    if (s.tokens.expiresAt - REFRESH_MARGIN_S > now) return s.tokens.accessToken;
    try {
      s.tokens = await opts.idp.refresh(s.tokens);
      return s.tokens.accessToken;
    } catch (e) {
      app.log.info({ reason: (e as Error).message }, "token refresh failed; signing out");
      store.delete(s.id);
      return undefined;
    }
  }

  // ---- sign-in --------------------------------------------------------------

  app.get("/auth/login", async (_req, reply) => {
    const { url, login } = await opts.idp.begin();
    const id = store.startLogin(login);
    reply.setCookie(LOGIN, id, { path: "/", httpOnly: true, secure, sameSite: "lax", maxAge: 600 });
    return reply.redirect(url.href);
  });

  app.get("/auth/callback", async (req, reply) => {
    const login = store.takeLogin(req.cookies[LOGIN]);
    reply.clearCookie(LOGIN, { path: "/" });
    if (!login) return reply.redirect("/?login_error=expired");
    try {
      // Built from APP_URL, never from the Host header.
      const callbackUrl = new URL(req.url, opts.appUrl);
      const { person, tokens } = await opts.idp.finish(callbackUrl, login);
      const s = store.create(person.subject, person.name, tokens);
      reply.setCookie(SESSION, s.id, { path: "/", httpOnly: true, secure, sameSite: "strict" });
      return reply.redirect("/");
    } catch (e) {
      app.log.warn({ reason: (e as Error).message }, "sign-in failed");
      return reply.redirect("/?login_error=failed");
    }
  });

  app.post("/auth/logout", async (req, reply) => {
    const s = session(req);
    store.delete(s?.id);
    reply.clearCookie(SESSION, { path: "/" });
    const url = s ? opts.idp.logoutUrl(s.tokens) : undefined;
    return { logoutUrl: url?.href ?? "/" };
  });

  // ---- the API the web UI calls --------------------------------------------

  app.get("/api/me", async (req, reply) => {
    const s = session(req);
    if (!s) return problem(reply, 401, "not signed in");
    return { name: s.name };
  });

  app.get("/api/agent", async (req, reply) => {
    if (!session(req)) return problem(reply, 401, "not signed in");
    try {
      return await opts.agent.info();
    } catch (e) {
      app.log.warn({ reason: (e as Error).message }, "agent card unavailable");
      return problem(reply, 502, "the agent is not reachable");
    }
  });

  app.post("/api/conversations", async (req, reply) => {
    const s = session(req);
    if (!s) return problem(reply, 401, "not signed in");
    return { id: store.newConversation(s).id };
  });

  function conversation(req: FastifyRequest<{ Params: { id: string } }>, reply: FastifyReply) {
    const s = session(req);
    if (!s) return void problem(reply, 401, "not signed in");
    // Only this session's own conversations exist for it.
    const c = s.conversations.get(req.params.id);
    if (!c) return void problem(reply, 404, "no such conversation");
    if (c.busy) return void problem(reply, 409, "the agent is still answering");
    return { s, c };
  }

  app.post<{ Params: { id: string }; Body: { text?: unknown } }>(
    "/api/conversations/:id/messages",
    async (req, reply) => {
      const found = conversation(req, reply);
      if (!found) return reply;
      const text = req.body?.text;
      if (typeof text !== "string" || !text.trim() || text.length > MAX_TEXT) {
        return problem(reply, 422, `text must be 1 to ${MAX_TEXT} characters`);
      }
      if (found.c.pending.size > 0) return problem(reply, 409, "answer the agent's question first");
      return run(reply, found.s, found.c, textMessage(found.c.contextId, text));
    },
  );

  app.post<{ Params: { id: string }; Body: { callId?: unknown; confirmed?: unknown } }>(
    "/api/conversations/:id/confirmations",
    async (req, reply) => {
      const found = conversation(req, reply);
      if (!found) return reply;
      const { callId, confirmed } = req.body ?? {};
      if (typeof callId !== "string" || typeof confirmed !== "boolean") {
        return problem(reply, 422, "callId (string) and confirmed (boolean) are required");
      }
      // Only a question the agent actually asked can be answered, and only
      // once: the browser cannot make up a call or replay a yes.
      const pending = found.c.pending.get(callId);
      if (!pending) return problem(reply, 409, "the agent is not waiting for this answer");
      found.c.pending.delete(callId);
      return run(reply, found.s, found.c, confirmationMessage(found.c.contextId, pending, confirmed));
    },
  );

  /** Sends one message to the agent and streams the run as NDJSON. */
  async function run(reply: FastifyReply, s: Session, c: Conversation, message: Message) {
    const token = await accessToken(s);
    if (!token) {
      reply.clearCookie(SESSION, { path: "/" });
      return problem(reply, 401, "your sign-in expired");
    }
    c.busy = true;
    const abort = new AbortController();
    let finished = false;
    // The browser went away (tab closed, new conversation): stop waiting on the agent.
    reply.raw.on("close", () => {
      if (!finished) abort.abort();
    });
    reply.hijack();
    reply.raw.writeHead(200, {
      "content-type": "application/x-ndjson; charset=utf-8",
      "cache-control": "no-store",
      "x-content-type-options": "nosniff",
    });
    const send = (e: UiEvent) => reply.raw.write(JSON.stringify(e) + "\n");
    const reader = new StreamReader();
    try {
      for await (const ev of opts.agent.stream(token, message, abort.signal)) {
        for (const e of reader.read(ev)) send(e);
      }
      c.pending = reader.state === "input_required" ? new Map(reader.confirms.map((x) => [x.callId, x])) : new Map();
      send({ type: "done", state: reader.state });
    } catch (e) {
      c.pending = new Map();
      if (e instanceof AgentRefused) {
        send({ type: "error", status: e.status, message: e.message });
      } else if (!abort.signal.aborted) {
        app.log.warn({ reason: (e as Error).message }, "agent call failed");
        send({ type: "error", status: 502, message: "the agent could not be reached" });
      }
    } finally {
      finished = true;
      c.busy = false;
      reply.raw.end();
    }
  }

  // ---- the web UI -----------------------------------------------------------

  if (opts.staticDir && existsSync(opts.staticDir)) {
    app.register(fastifyStatic, { root: opts.staticDir, index: "index.html" });
    app.setNotFoundHandler((req, reply) => {
      if (req.method === "GET" && !req.url.startsWith("/api/") && !req.url.startsWith("/auth/")) {
        return reply.type("text/html").sendFile("index.html");
      }
      return problem(reply, 404, "not found");
    });
  }

  return app;
}

// Configuration from the environment, checked once at start.

import { readFileSync } from "node:fs";

export interface Config {
  /** The app's public base URL, e.g. https://ops.example. Redirects and the
   * Origin check use this, never the request's Host header. */
  appUrl: URL;
  listenHost: string;
  listenPort: number;
  /** The agent's A2A base URL (its card is at /.well-known/agent-card.json). */
  agentUrl: URL;
  oidc: {
    issuer: URL;
    clientId: string;
    clientSecret: string;
    /** Scopes for the person's access token. Its audience must be the agent:
     * Keycloak via an audience mapper, Entra via the agent's API scope
     * (api://<agent app id>/<scope>). */
    scope: string;
    /** Allow an http:// issuer (local Keycloak only). */
    allowHttp: boolean;
  };
  cookieSecure: boolean;
  /** Idle lifetime of a session in seconds. */
  sessionIdleSeconds: number;
  /** Directory of the built web UI. */
  staticDir: string;
}

function env(name: string, fallback?: string): string {
  const value = process.env[name] ?? fallback;
  if (value === undefined || value === "") throw new Error(`${name} is required`);
  return value;
}

function secret(name: string): string {
  const file = process.env[`${name}_FILE`];
  if (file) return readFileSync(file, "utf8").trim();
  return env(name);
}

function url(name: string, fallback?: string): URL {
  const raw = env(name, fallback);
  try {
    return new URL(raw);
  } catch {
    throw new Error(`${name} is not a URL: ${raw}`);
  }
}

export function loadConfig(): Config {
  const appUrl = url("APP_URL", "http://localhost:3000");
  const issuer = url("OIDC_ISSUER");
  const allowHttp = (process.env.OIDC_ALLOW_HTTP ?? "false") === "true";
  if (issuer.protocol !== "https:" && !allowHttp) {
    throw new Error("OIDC_ISSUER must be https (set OIDC_ALLOW_HTTP=true only for a local IdP)");
  }
  return {
    appUrl,
    listenHost: process.env.HOST ?? "0.0.0.0",
    listenPort: Number(process.env.PORT ?? "3000"),
    agentUrl: url("AGENT_URL"),
    oidc: {
      issuer,
      clientId: env("OIDC_CLIENT_ID"),
      clientSecret: secret("OIDC_CLIENT_SECRET"),
      scope: env("OIDC_SCOPE", "openid profile"),
      allowHttp,
    },
    cookieSecure: (process.env.COOKIE_SECURE ?? String(appUrl.protocol === "https:")) === "true",
    sessionIdleSeconds: Number(process.env.SESSION_IDLE_SECONDS ?? "28800"),
    staticDir: process.env.STATIC_DIR ?? new URL("../dist", import.meta.url).pathname,
  };
}

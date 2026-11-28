// node server/main.ts — see README.md (section "A web app for people") for the environment.

import { a2aAgent } from "./agent.ts";
import { buildApp } from "./app.ts";
import { loadConfig } from "./config.ts";
import { discoverIdp } from "./oidc.ts";

const config = loadConfig();
const idp = await discoverIdp(config);
const app = buildApp({
  appUrl: config.appUrl,
  cookieSecure: config.cookieSecure,
  sessionIdleSeconds: config.sessionIdleSeconds,
  staticDir: config.staticDir,
  idp,
  agent: a2aAgent(config.agentUrl),
  logger: true,
});

for (const signal of ["SIGINT", "SIGTERM"] as const) {
  process.on(signal, () => {
    app.close().then(() => process.exit(0));
  });
}

await app.listen({ host: config.listenHost, port: config.listenPort });

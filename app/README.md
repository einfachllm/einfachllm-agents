# A web app for people, in front of one agent

A small web app where a person signs in with their company account (Keycloak
or Entra ID) and talks to one agent from this template, for example the Helm
agent. The agent works **on that person's behalf**: every model and tool call
is narrowed by the gateway to what the agent **and** the person may do, and
every change waits for the person's yes in the app.

```
browser ──cookie──► app (this)  ──Bearer <person's token>──► agent (A2A, AGENT_DELEGATION=required)
   │                 │ holds the tokens                         │ exchanges the token at the IdP
   └──login──► IdP ◄─┘ (code + PKCE)                            ▼
                                                     einfachllm /v1 + /mcp  (agent ∩ person)
```

It is an example like the rest of this directory: a starting point, not a
hardened product.

## How it works

- **Backend for frontend.** A Node server (`server/`) signs the person in as
  a confidential OIDC client (authorization code + PKCE) and keeps the tokens
  in its own memory. The browser holds only an httpOnly, `Secure`,
  `SameSite=Strict` session cookie, so a script on the page cannot read a token.
- **The agent stays inside the cluster.** Only the app's pod calls it (the
  agent chart's `a2a.allowFromNamespaces`); it gets no Ingress.
- **A2A 1.0 with `@a2a-js/sdk`.** Each call carries the person's access token
  as `Authorization: Bearer`. It goes only to the origin of `AGENT_URL`: if the
  agent card advertises another host, the app refuses to start the call.
  Tokens are refreshed shortly before they expire; a failed refresh signs the
  person out.
- **Conversations belong to a session.** The agent keys its conversations by
  the A2A context id, not by the person, so the app creates every context id
  itself and never takes one from the browser. Another session's conversation
  is a 404.
- **Confirmations.** When a tool may change something, the agent pauses the
  task (`INPUT_REQUIRED` with `adk_request_confirmation`). The app shows the
  tool and its exact arguments and sends back the answer ADK asked for. Only a
  question the agent really asked can be answered, and only once. The browser
  cannot make up a tool call or replay a yes. No new turn is accepted while a
  question is open.
- **Refusals.** The agent answers 401 for a token the IdP refuses and 403 for
  a person the gateway does not let use the agent (not in its
  `delegation_teams`). The app shows both; other failures are logged in the
  app and shown without detail.
- **Hardening.** State changes are JSON POSTs that must carry the app's own
  `Origin`; a strict CSP; the request log has paths only (the callback's query
  holds the authorization code); redirects are built from `APP_URL`, never from
  the `Host` header.

Sessions live in memory: run one replica, and a restart signs everyone out.
The agent's own sessions are in memory too (see the main README).

## Configuration

| Variable | Meaning |
| --- | --- |
| `APP_URL` | Public URL of the app, e.g. `https://ops.example.com`. Register `<APP_URL>/auth/callback` (and `<APP_URL>/` for logout) at the IdP. |
| `AGENT_URL` | The agent's A2A base URL, e.g. `http://helm-agent.agents.svc:8080`. |
| `OIDC_ISSUER` | Keycloak: `https://sso.example/realms/acme`. Entra ID: `https://login.microsoftonline.com/<tenant id>/v2.0`. Must be https unless `OIDC_ALLOW_HTTP=true` (local only). |
| `OIDC_CLIENT_ID`, `OIDC_CLIENT_SECRET` (or `OIDC_CLIENT_SECRET_FILE`) | The app's own client at the IdP. |
| `OIDC_SCOPE` | Scopes for the person's token; its audience must be the agent (below). Default `openid profile`. |
| `HOST`, `PORT` | Listen address (default `0.0.0.0:3000`). |
| `COOKIE_SECURE` | Default: true when `APP_URL` is https. Plain http only for local runs. |
| `SESSION_IDLE_SECONDS` | Idle session lifetime, default 8 hours. |

### Keycloak

Next to the setup in the main README (gateway client, agent client with
standard token exchange, `gateway-audience` scope):

- A confidential client for the app (`agent-app`), standard flow on, redirect
  URI `<APP_URL>/auth/callback`, post-logout redirect `<APP_URL>/`.
- An **audience mapper** on that client that adds the agent's client
  (`helm-agent`) to the access token. Without it the agent's token exchange is
  refused and the app shows "the agent refused the sign-in".
- `OIDC_SCOPE=openid profile`.

`e2e/realm.json` is a complete working realm (with test passwords; do not use
it as is).

### Microsoft Entra ID

- The agent's app registration exposes an API scope, e.g.
  `api://<agent app id>/access_as_user`; the agent redeems tokens for it with
  On-Behalf-Of (`DELEGATION_FLOW=entra`, see [docs/delegation.md](https://github.com/einfachllm/einfachllm/blob/main/docs/delegation.md)).
- An app registration for the app: a web platform with redirect URI
  `<APP_URL>/auth/callback`, a client secret, and the delegated permission to
  the agent's scope.
- `OIDC_SCOPE=openid profile offline_access api://<agent app id>/access_as_user`.
  The access token is then for the agent; `offline_access` gives the refresh
  token.

Entra ID is not tested end to end here (no tenant); it uses the same OIDC code
path as Keycloak, with the agent's side unit-tested for the On-Behalf-Of form.

## Run it locally

You need the agent running with delegation (main README, "Acting on behalf of
a person"), Node 22.18 or newer:

```bash
cd app
npm ci && npm run build
APP_URL=http://localhost:3000 AGENT_URL=http://127.0.0.1:8081 \
OIDC_ISSUER=http://localhost:8180/realms/acme OIDC_ALLOW_HTTP=true \
OIDC_CLIENT_ID=agent-app OIDC_CLIENT_SECRET=... npm start
```

`npm run dev` serves the UI with hot reload on :5173 and passes `/api` and
`/auth` to the server on :3000 (start that with `APP_URL=http://localhost:5173`
and register that callback).

## Run it on Kubernetes

```bash
docker build -t agent-app app
kubectl create namespace ops-portal
kubectl -n ops-portal create secret generic agent-app-oidc --from-literal=client-secret=...
helm install ops-portal app/chart -n ops-portal \
  --set appUrl=https://ops.example.com \
  --set oidc.issuer=https://sso.example/realms/acme --set oidc.clientId=agent-app \
  --set oidc.clientSecret.name=agent-app-oidc \
  --set ingress.enabled=true --set ingress.className=nginx --set ingress.tlsSecret=ops-tls
```

and let the app's namespace reach the agent: `a2a.allowFromNamespaces:
[ops-portal]` in the agent's values (already in
`agents/helm_agent/values-delegation.yaml`). `agent.name` (default
`helm-agent`) and `agent.namespace` name the agent; the app calls
`http://<name>.<namespace>.svc:<port>`, the origin the agent's card
advertises. The platform chart (`../deploy/`) installs the app in front of
the ops assistant with all of this set.

The chart runs one pod (sessions are in memory) as non-root with a read-only
root filesystem, no capabilities and no ServiceAccount token. Its
NetworkPolicy admits only the ingress controller's namespace and lets the pod
reach DNS, the agent's pods and the IdP. Set `networkPolicy.idp.namespace`
(Keycloak in the cluster) or `networkPolicy.idp.cidrs`; with neither, HTTPS to
anywhere is allowed for the IdP. The chart refuses an `appUrl` that is not
https and an Ingress without TLS.

## Tests

```bash
npm test            # server unit tests (node:test)
npm run typecheck
```

They cover the A2A translation (the confirmation request in the shape ADK
sends, its repetition with `INPUT_REQUIRED`, the placeholder result of the
paused call), sign-in (callback URL from `APP_URL`, single-use login state,
wrong state), the cookie flags, the Origin/JSON check, one person not reaching
another's conversation, confirmations (only asked ones, once, on the waiting
task), token refresh and sign-out on a failed refresh, the agent's 401/403,
and that the person's token goes only to the agent's origin, also with
concurrent calls.

### End to end

`e2e/` runs the real pieces: Keycloak (`realm.json`), einfachllm, the Helm
agent with `AGENT_DELEGATION=required`, the real `helm-mcp` server and this app,
and drives a browser. Two parts are stand-ins: `fake_model.py` is a scripted
OpenAI-compatible model (the test checks the wiring, not a model's judgment),
and `fake_helm.sh` replaces `helm` so no cluster is needed; it logs every real
rollback to `$FAKE_HELM_LOG`.

1. Keycloak: `docker run --network host -v $PWD/e2e/realm.json:/opt/keycloak/data/import/realm.json:ro quay.io/keycloak/keycloak:26.4.2 start-dev --import-realm --http-port=8180`
2. The model: `python e2e/fake_model.py 11434`
3. einfachllm (`einfachllm serve --data-dir <dir>`) with a config that has a
   provider at `http://127.0.0.1:11434` and model `fake-tools`, the Keycloak
   delegation issuer (`issuer: http://localhost:8180/realms/acme`, `audience:
   einfachllm-gateway`, `user_claim: preferred_username`) and the users
   `alice` (team `ops`) and `bob` (another team); then, as in the main README,
   register the `helm` MCP server, provision `helm-agent`, bind its key's
   `delegation_client` to `helm-agent` and set `delegation_teams: ["ops"]`.
4. `helm-mcp` from the repository root: `MCP_HOST=127.0.0.1 MCP_PORT=9000 MCP_NAMESPACES=demo HELM_BIN=$PWD/app/e2e/fake_helm.sh FAKE_HELM_LOG=/tmp/helm-writes.log python -m tools.helm_mcp.server`
5. The agent on :8081 with `AGENT_DELEGATION=required`, `DELEGATION_CLIENT_ID=helm-agent`,
   `DELEGATION_CLIENT_SECRET=helm-agent-secret`, `DELEGATION_AUDIENCE=einfachllm-gateway`,
   `DELEGATION_SCOPE=gateway-audience`, the token URL of the realm, `EINFACHLLM_MODEL=fake-tools`.
6. The app as in "Run it locally", `OIDC_CLIENT_SECRET=agent-app-secret`.
7. `FAKE_HELM_LOG=/tmp/helm-writes.log node e2e/browser.mjs [screenshot dir]`
   (needs `playwright` with Chromium: `npm i -D playwright && npx playwright install chromium`).

### The agent chain

`e2e/chain.mjs` drives the ops assistant: Alice asks about namespace shop,
the assistant asks the deployment watcher through the gateway, and the
watcher's findings come back; it checks the gateway's usage rows (every
watcher call in one chain at depth 1 for alice), that the watcher's own
credential is refused outside a chain, and that Bob is refused. The stack:
Keycloak and the model as above; `k8s-mcp` with `KUBECTL_BIN=e2e/fake_kubectl.sh`
(or a real kubectl); the setup with a plan like the one in
`einfachllm_agent/provision.py` (local URLs, keys instead of workload
identity); the watcher and the assistant (`AGENT_DELEGATION=required`,
`DELEGATION_CLIENT_ID=ops-assistant`) on their own ports; the app with
`AGENT_URL` at the assistant. Then
`GATEWAY_URL=… ADMIN_KEY=… WATCHER_KEY=… node e2e/chain.mjs`.

## What was tested

Against an einfachllm build from before the 0.3.0 release (`serve`, SQLite; its history was later squashed into 0.3.0), Keycloak 26.4.2,
`google-adk` 2.15.1 with `a2a-sdk` 1.3.1 (A2A protocol 1.0, JSON-RPC),
`@a2a-js/sdk` 1.3.0, Node 22.23, Chromium through Playwright:

- Alice (in the agent's delegation team) signs in at Keycloak in the browser.
  A status question runs read-only tools without a question. "Roll back web":
  the dry run runs at once, the real rollback shows one confirmation card with
  the exact arguments (`dry_run false`), nothing has run and the input is
  locked. "Run it": the rollback runs exactly once (fake helm log) and the
  agent reports it. A second rollback, declined: nothing runs, the agent says
  so. Three full runs: three real rollbacks, one per run.
- Every model and MCP usage row in the gateway names `helm-agent` as the user
  and `alice` as `delegator`.
- Bob (valid at Keycloak, not in a delegation team): the gateway refuses him
  (403 from the agent's access check), the app shows "You may not use this
  agent", nothing runs and no usage row is written.
- `POST /api/conversations` without a session: 401.
- German UI at phone width (390 px): no horizontal scrolling.
- The image: built, started with a read-only root filesystem, all
  capabilities dropped and uid 1000; it serves the UI, `/api/me` is 401 and
  `/auth/login` redirects to Keycloak.
- The chart: `helm lint`; `helm template` with the defaults, with Ingress and
  an in-cluster IdP namespace, with IdP CIDRs; it refuses an http `appUrl`, an
  Ingress without `tlsSecret` and a missing issuer.

Not tested: Entra ID end to end, the chart on a real cluster (`kubectl apply
--dry-run=server`, NetworkPolicies with a CNI), a real model, and a real
`helm` against a cluster through the app.

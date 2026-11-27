# Agents on Google ADK behind einfachllm (template + two examples)

A small template for building agents with [Google ADK](https://google.github.io/adk-docs/)
that run **behind einfachllm**, and two agents built on it:

| Agent | What it does | Tools (MCP server) | Writes |
| --- | --- | --- | --- |
| `agents/helm_agent` | inspects, upgrades and rolls back Helm releases | `helm` (`tools/helm_mcp`) | yes, after a human confirms |
| `agents/deploy_watcher` | checks deployments for anomalies and reports them, on demand or on a schedule | `k8s` (`tools/k8s_mcp`, read-only) | none |

[`app/`](app/README.md) is a small web app in front of one agent: people sign
in (Keycloak or Entra ID), the agent acts on their behalf, and they confirm its
changes in the browser.

It is **an example, not part of einfachllm**: a starting point for your own
agents, not a hardened product.

```
             ┌────────────────── einfachllm ──────────────────┐
 caller ───► │ /a2a/<agent>  ─────────────────────────────────┼──► agent pod (ADK, A2A server)
             │                                                │      no cluster rights
             │ /v1   ◄────────────────────────────────────────┼───── model calls
             │ /mcp  ◄────────────────────────────────────────┼───── tool calls
             │   │  tool catalog, tool policies, argument     │
             │   │  rules, guardrails, limits, audit          │
             └───┼────────────────────────────────────────────┘
                 ├──► helm-mcp  (Helm rights in the managed namespaces)
                 └──► k8s-mcp   (`view` in the watched namespaces)
```

## What every agent gets from the template

An agent is one file: a name, a description, an instruction and the MCP
servers it uses.

```python
from einfachllm_agent import build_agent

root_agent = build_agent(
    name="deploy_watcher",
    description="Watches Kubernetes deployments and reports anomalies.",
    instruction="You watch Kubernetes deployments and report anything unusual. ...",
    mcp_servers=["k8s"],
)
```

`einfachllm_agent` does the rest, the same way for every agent:

- **Model calls go to the gateway's `/v1`** (ADK's LiteLLM client); the model
  is `EINFACHLLM_MODEL`, a model or alias in the gateway, so it changes
  without a redeploy.
- **Tools come from the gateway's `/mcp`**, only those of the named servers.
- **Credential:** the agent's own key (`EINFACHLLM_API_KEY`) or a projected
  ServiceAccount token (`EINFACHLLM_TOKEN_FILE`, [workload identity](../../docs/workload-identity.md)),
  read on every request so a rotated token is picked up.
- **Run correlation:** `X-EinfachLLM-Agent` and the ADK session id as
  `X-EinfachLLM-Session` on every model and tool call, so one run is one
  session in the gateway's usage views (log tags, never a credential).
- **One confirmation rule, read from the tool annotations:** a tool marked
  read-only, or explicitly non-destructive, runs at once; anything else
  (including a tool without annotations) pauses the run and asks a human,
  unless the call is a `dry_run`. Over A2A that is a task in `INPUT_REQUIRED`
  with an `adk_request_confirmation` request. Because the rule reads what the
  gateway lists, an admin who marks a tool *high risk* in the gateway's tool
  catalog makes every agent ask before calling it, with no code change.
- **Acting on behalf of a person** (optional, [below](#acting-on-behalf-of-a-person)):
  the agent takes a person's token from the app, exchanges it at the IdP and
  every gateway call is narrowed to what the agent **and** that person may do.
- **Platform rules in every prompt** (`BASE_RULES`): act only through tools,
  never invent values, name namespaces, dry run first. `AGENT_NAMESPACES`
  adds the agent's scope.
- **Three ways to run it, same code:** `python -m einfachllm_agent.chat
  <module>` (terminal, or a scheduled check with `--no`), `einfachllm_agent.serve`
  (A2A server for `upstreams.a2a`, the module from `AGENT_MODULE`), and
  `adk web agents` (ADK's dev UI; it needs the template installed, `pip
  install -e .`).

## Build a new agent

1. **Tools.** Use an MCP server the gateway already has, or write one: copy
   `tools/k8s_mcp/server.py`, keep the shared plumbing in `tools/common.py`,
   and mark every tool `READ` or `WRITE`. Give the server only the
   Kubernetes rights its tools need, and check every argument that goes onto
   a command line: the model chooses them, and a prompt injection can steer
   the model. `check_namespace`/`check_name` refuse anything that is not a
   Kubernetes name, and `--` before positional arguments keeps a value from
   being read as a flag.
2. **Agent.** Copy `agents/deploy_watcher/` to `agents/<name>/`, write the
   instruction (what it is for, how it works, how it reports) and list its
   MCP servers.
3. **Gateway.** Register the MCP server (`POST
   /admin/api/config/items/mcp_servers`, then `POST /admin/reload`),
   provision the agent (`PUT /admin/api/agents/<id>`, it gets a team of its
   own) and give that team a tool policy that allows only its servers (below).
4. **Deploy.** `helm install <name> chart/ -n agents -f agents/<name>/values.yaml`.

`pytest` (see [Tests](#tests)) checks that every agent module loads.

## Run it locally

You need a running einfachllm (`einfachllm serve`), Python 3.11+, `helm` and
`kubectl` with a cluster in your kubeconfig, and a model behind the gateway
that supports tool calling (see [Models](#models)).

```bash
cd examples/adk-agents
python -m venv .venv && . .venv/bin/activate
pip install -e ".[test]"     # the template package, its dependencies and pytest
export ADMIN="Authorization: Bearer $EINFACHLLM_MASTER_KEY" GW=http://127.0.0.1:8000
```

**1. Start the tool servers** (they use your kubeconfig):

```bash
MCP_HOST=127.0.0.1 MCP_PORT=9000 MCP_NAMESPACES=demo MCP_CHART_SOURCES=oci://registry.example/charts/ \
  python -m tools.helm_mcp.server &
MCP_HOST=127.0.0.1 MCP_PORT=9001 MCP_NAMESPACES=shop python -m tools.k8s_mcp.server &
```

**2. Register them in the gateway** (or on the *MCP servers* page):

```bash
for s in helm:9000 k8s:9001; do
  curl -X POST $GW/admin/api/config/items/mcp_servers -H "$ADMIN" -H 'content-type: application/json' \
    -d "{\"entry\": {\"id\": \"${s%%:*}\", \"region\": \"local\", \"base_url\": \"http://127.0.0.1:${s##*:}/mcp\"}}"
done
curl -X POST $GW/admin/reload -H "$ADMIN"
```

For production, register with `"new_tools": "pending"` and approve tools on
the server's Tools tab.

**3. Provision each agent** (re-runnable; the key is shown on the first call
only). The owner is a human user of the org who answers for the agent:

```bash
curl -X PUT $GW/admin/api/agents/deploy-watcher -H "$ADMIN" -H 'content-type: application/json' \
  -d '{"org": "local", "owner": "alice", "description": "Watches deployments for anomalies",
       "key": {"name": "deploy-watcher", "allowed_models": ["qwen2.5:7b"]}}'
```

**4. Allow each agent only its own tools.** A key reaches every MCP server
unless a policy says otherwise; the template's own filter is a convenience,
the gateway is the boundary:

```bash
curl -X POST $GW/admin/api/policies -H "$ADMIN" -H 'content-type: application/json' \
  -d '{"name": "tools-k8s-read", "kind": "tool_access", "servers": {"allow": ["k8s"], "deny": []}}'
# activate the returned id, then attach it to the agent's team
curl -X POST $GW/admin/api/policies/<id>/activate -H "$ADMIN" -H 'content-type: application/json' -d '{}'
curl -X PUT $GW/admin/api/teams/deploy-watcher/tool-policy -H "$ADMIN" -H 'content-type: application/json' \
  -d '{"policy": "tools-k8s-read"}'
```

**5. Talk to it:**

```bash
export EINFACHLLM_URL=$GW EINFACHLLM_MODEL=qwen2.5:7b EINFACHLLM_API_KEY=ein_...
AGENT_NAMESPACES=shop python -m einfachllm_agent.chat agents.deploy_watcher \
  --no "Check namespace shop for anything unusual and report."
AGENT_NAMESPACES=demo python -m einfachllm_agent.chat agents.helm_agent   # interactive
```

**6. Optional: serve one over A2A behind the gateway.**

```bash
AGENT_MODULE=agents.deploy_watcher A2A_PUBLIC_HOST=127.0.0.1 A2A_PUBLIC_PORT=8081 \
  uvicorn einfachllm_agent.serve:app --host 127.0.0.1 --port 8081
```

Add it to `upstreams.a2a` (`{id: deploy-watcher, region: local, base_url:
http://127.0.0.1:8081/}`) in the config editor, reload, and link it to the
agent identity with `PATCH /admin/api/users/deploy-watcher {"a2a_agent":
"deploy-watcher"}`. Callers then use `$GW/a2a/deploy-watcher` with their own
key.

## Acting on behalf of a person

By default an agent acts with its own rights: whoever may call it gets what
the agent may do. For agents that change things for people (the Helm agent in
production), let the agent act **for** the person instead, with einfachllm's
delegation ([docs/delegation.md](../../docs/delegation.md)):

```
person ──login──► app ──(person's token, audience = agent)──► agent's A2A endpoint
                                                           │ 1. exchange at the IdP
                                                           │    (Keycloak token exchange / Entra On-Behalf-Of)
                                                           │ 2. ask the gateway: may this person use me?
                                                           ▼
          einfachllm ◄── Authorization: the agent's key or workload token
                     ◄── EinfachLLM-On-Behalf-Of: the exchanged token (audience = gateway, azp = agent)
```

- **The exchange is the check.** The IdP refuses a forged, expired or foreign
  token, and the agent answers that request 401 before anything runs. The
  agent never trusts a user id it is told.
- **The gateway decides the rest.** The agent asks it once per person token
  (`GET /v1/models`); a person outside the agent's `delegation_teams` gets 403
  before anything runs. Every model and tool call then carries the person, the
  gateway narrows models and MCP tools to the intersection of agent and person,
  and its usage rows name the person as `delegator`.
- **Tokens stay out of the conversation.** The person's token goes only to the
  IdP and the exchanged one only to the gateway; neither is put into a prompt or
  the session history. Exchanged tokens are cached until shortly before expiry.
- **`required` fails closed**: a call without a person is refused, also a call
  path that lost the person on the way.

The person's token reaches the agent from the app, not through the gateway's
`/a2a`, which passes no caller credentials on. So the app calls the agent
directly (`a2a.allowFromNamespaces` in the chart opens the NetworkPolicy for
it); calls through `/a2a` reach a `required` agent without a person and are
refused, and an `optional` agent serves them with its own rights. With
delegation on, leave `api_key` unset on the agent's `upstreams.a2a` entry: the
middleware would take that bearer for a person token.

[`app/`](app/README.md) is such an app: people sign in with Keycloak or Entra
ID, talk to one agent over A2A and answer its confirmations in the browser.

**Set it up (Keycloak):**

1. In Keycloak: a client for the gateway (`einfachllm-gateway`); the agent as
   a confidential client with *Standard token exchange* on; a client scope
   with an audience mapper for `einfachllm-gateway`, optional on the agent
   client; and an audience mapper on the app's client so the person's tokens
   carry the agent (`helm-agent`) in `aud`.
2. In the gateway (config editor, `access.delegation.issuers`): the realm as
   issuer, audience `einfachllm-gateway`, `user_claim: preferred_username`.
   Then bind the agent's key and say who may delegate:

   ```bash
   curl -X PATCH $GW/admin/keys/<agent key id> -H "$ADMIN" -H 'content-type: application/json' \
     -d '{"delegation_client": {"issuer": "keycloak", "client_id": "helm-agent"}}'
   curl -X PATCH $GW/admin/api/users/helm-agent -H "$ADMIN" -H 'content-type: application/json' \
     -d '{"delegation_teams": ["ops"]}'
   ```

3. The agent's environment (or the chart's `delegation` values, see
   `agents/helm_agent/values-delegation.yaml`):

   ```bash
   AGENT_DELEGATION=required DELEGATION_FLOW=keycloak \
   DELEGATION_TOKEN_URL=https://sso.example/realms/acme/protocol/openid-connect/token \
   DELEGATION_CLIENT_ID=helm-agent DELEGATION_CLIENT_SECRET_FILE=/var/run/secrets/delegation/client-secret \
   DELEGATION_AUDIENCE=einfachllm-gateway DELEGATION_SCOPE=gateway-audience
   ```

For Entra ID use `DELEGATION_FLOW=entra` and `DELEGATION_SCOPE=api://<gateway
app id>/access_as_user` (On-Behalf-Of); the gateway side is in
[docs/delegation.md](../../docs/delegation.md#microsoft-entra-id-on-behalf-of).
To try it in a terminal: `python -m einfachllm_agent.chat agents.helm_agent
--user-token-file <file with the person's access token>`.

A scheduled check has no person behind it: the chart refuses `schedule` with
`delegation.mode=required`.

## Run it on Kubernetes

```bash
docker build --target agent    -t adk-agent .    # one image for every agent
docker build --target helm-mcp -t helm-mcp .
docker build --target k8s-mcp  -t k8s-mcp .
kubectl apply -f k8s/                             # the tool servers
helm install helm-agent     chart/ -n agents -f agents/helm_agent/values.yaml
helm install deploy-watcher chart/ -n agents -f agents/deploy_watcher/values.yaml
```

`chart/` deploys any agent from the template; an agent's `values.yaml` sets
`agent.module`, its namespaces and, if wanted, a schedule:

- a ServiceAccount with **no** Kubernetes rights and no API token mounted,
  and a projected token for the gateway's audience instead. Trust the cluster
  as a workload issuer and bind the agent's key to
  `system:serviceaccount:agents:<release>` ([workload identity](../../docs/workload-identity.md)),
  e.g. in the provisioning call: `"key": {"name": "deploy-watcher", "workload":
  {"issuer": "<issuer id>", "subject": "system:serviceaccount:agents:deploy-watcher"}}`.
  No secret is created or stored. (`gateway.apiKeySecret` uses a key from a
  Secret instead.)
- `a2a.enabled`: a Deployment + Service serving A2A, and a NetworkPolicy so
  only the gateway's namespace reaches it (the endpoint has no auth of its own).
- `schedule.enabled`: a CronJob that runs the agent with `schedule.prompt`
  and declines every confirmation; the report is in the job's log. The
  watcher's values check namespace `shop` every 15 minutes.

`k8s/` holds the tool servers: `helm-mcp` with `edit` in the managed
namespace, `k8s-mcp` with `view` in the watched one, each behind a
NetworkPolicy that admits only the gateway. `helm-mcp` upgrades only from the
chart sources in `MCP_CHART_SOURCES` (prefixes such as
`oci://registry.example/charts/`; empty = no upgrades). Its dry run needs no
confirmation but still pulls and renders the chart, so an open chart argument
would let a steered model fetch any chart from anywhere.

Sessions live in memory: a restarted pod forgets its conversations. For
production, give ADK a persistent session service (for example
`DatabaseSessionService` with Postgres, from the `google-adk[db]` extra).

To keep agents in their own repository, install the template as a package:
`pip install "einfachllm-agent @ git+https://github.com/einfachllm/einfachllm#subdirectory=examples/adk-agents"`.

## Tests

```bash
pip install -e ".[test]" && python -m pytest
```

Unit tests for the template: the confirmation rule for every annotation shape
(mcp 1.x and 2.x models, raw dicts, `dry_run` as bool or string), credential
handling and token re-reads, the headers, `build_agent`, that every agent
under `agents/` loads, and delegation against a fake IdP (the Keycloak and
Entra request forms, caching and renewal, refusals, `required`/`optional`,
and the A2A middleware's 401/403 answers).

Unit tests for the tool servers (`tests/test_tool_servers.py`, against a fake
binary that echoes its arguments): flag-like release, pod and container names,
namespaces and label selectors are refused, names follow `--`, charts only
from `MCP_CHART_SOURCES` (also for a dry run; upgrades off without it),
plain versions and value paths only, and `--set` values escaped so `x,b=evil`
cannot set a second key. With a `helm` on PATH (or `HELM_TEST_BIN`), one test
renders those values through real `helm template`. A refusal reaches the
model with its reason (`Refused` is an MCP `ToolError`; the SDK hides the
message of any other exception), so the model can correct the call.

## Models

The agents need a model with tool calling. With small local models the wiring
works but the judgment is unreliable. In our runs `qwen2.5:7b` found all three
problems of the test namespace (a crash loop, a wrong image tag, a stuck pod)
and left the healthy deployment alone, but once opened its report with "OK"
above its own findings; for the Helm agent it found the cause of a failed
upgrade but proposed `kubectl apply` instead of a rollback. Use a capable model
for real work, and do not alert on the first line of a scheduled report
without checking it against a model you trust.

## What was tested

Against `einfachllm serve` (SQLite, built from this branch), Ollama
(`qwen2.5:1.5b`, `qwen2.5:7b`), `helm` v3.16.4, `kubectl` v1.31 and a local
kube-apiserver + etcd, with `google-adk` 2.15.0 and `mcp` 2.3.0. That API
server runs no controllers or kubelet, so the test namespace's deployment and
pod states were written directly (status subresource) and container logs
cannot be read there.

- Both agents provisioned with `PUT /admin/api/agents/{id}`; a re-run is
  `unchanged`. A team tool policy per agent: the watcher's key lists only the
  four `k8s__*` tools, and calling `helm__rollback_release` with it answers
  `unknown tool`.
- Deploy watcher: listed deployments, pods and warning events through `/mcp`
  without any confirmation (read-only tools) and reported the three problems.
- Helm agent on the template: a read without confirmation; a `dry_run=false`
  rollback asked, was confirmed and made a new revision in the cluster.
- Marking `k8s__pod_logs` high risk in the gateway's catalog: the gateway lists
  it with `destructiveHint: true` and the watcher asked before calling it.
- Over A2A: the watcher served by `einfachllm_agent.serve`, registered in
  `upstreams.a2a`, answered `SendMessage` through `/a2a/deploy-watcher`. The
  earlier run of the Helm agent also showed a write request arriving at the
  caller as `INPUT_REQUIRED`.
- Workload identity (earlier run, same code path): a token from `kubectl
  create token --audience einfachllm` as the credential; another audience is
  refused (401, audited `auth.workload_audience`).
- The chart: `helm lint`, and `helm template` for both agents applied with
  `kubectl apply --dry-run=server`; the same for `k8s/`.
- `pip install` of the template into a clean environment; `python -m pytest`
  (27 passed).
- Delegation against a real Keycloak 26.4.2 (standard token exchange) and
  einfachllm with Stage B: the Helm agent with `AGENT_DELEGATION=required`,
  called directly by an "app" with person tokens. No token and a forged token:
  401 before anything ran. Alice (in the agent's delegation team): the run
  completed and every model and MCP usage row names `delegator: alice`. Bob
  (valid at Keycloak, not in a delegation team): 403 "this person may not use
  this agent" from the gateway check, nothing ran. With a personal tool policy
  denying Helm writes on Alice, the agent acting for her sees only the four
  read tools and a call to `helm__rollback_release` answers `unknown tool`,
  while the agent alone still sees all six. The terminal runner refuses a
  missing or forged person token (exit 2) and serves Alice's.
- The chart with `values-delegation.yaml`: `helm lint`, server dry run, the
  Secret mount and the extra NetworkPolicy namespace; `schedule` with
  `required` fails to render with its message.

Answering a confirmation over A2A was tested later through the web app,
against Keycloak with delegation `required` ([app/README.md](app/README.md#what-was-tested)).

Not tested: building the container images,
the chart and manifests on a real cluster with a CNI, `pod_logs` against a
real kubelet, and the Entra ID flow (its request form is unit-tested only).

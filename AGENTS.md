# AGENTS.md

Operating instructions for coding agents working in this repo. `CLAUDE.md` is a symlink to this file; edit here.

**Working code only. Finish the job. Plausibility is not correctness.**

## Operating rules

- No flattery or filler. Start with the answer or the action.
- Disagree when the premise is wrong; say so before doing the work.
- Never fabricate file paths, API names or test results. Read the file or run the command.
- If a task has two plausible interpretations, stop and ask.
- State the plan and the verification before editing, then run the verification and read the output.
- Change only what the request requires; fix side findings (a bug, a doc/code mismatch, a stale comment) in their own commit.
- Never report "done" from a plausible-looking diff.

## What this is

Agents on Google ADK that run behind the [einfachllm](https://github.com/einfachllm/einfachllm) gateway, and everything to deploy them:

- `einfachllm_agent/` — the template: `build_agent`, gateway credential and headers, MCP tools with the confirmation rule, delegation (acting for a person), agent chains (`chain.py`), A2A serving (`serve.py`), the terminal runner (`chat.py`) and the gateway setup (`provision.py`).
- `agents/` — `ops_assistant` (talks with people, asks the watcher), `deploy_watcher` (chain-only, read-only Kubernetes checks), `helm_agent` (Helm changes after a person confirms).
- `tools/` — MCP tool servers: `k8s_mcp` (read-only), `helm_mcp`; shared argument checks in `common.py`.
- `app/` — the web app (Node BFF + React): sign-in, chat, confirmations. Its own README.
- `chart/` (one agent), `app/chart/` (the app), `deploy/` (the platform: both agents, the app, k8s-mcp and the setup job), `k8s/` (single tool server manifests).

The gateway is a separate product; this repo talks to it only over HTTP (`/v1`, `/mcp`, `/a2a`, the admin API). See README "Compatibility" for the einfachllm version.

## Commands

All from the repository root unless noted.

- Python: `python -m venv .venv && . .venv/bin/activate && pip install -e ".[test]" && python -m pytest`
  (`HELM_TEST_BIN=<helm>` or a `helm` on PATH runs the one test against real helm).
- App (from `app/`): `npm ci && npm test && npm run typecheck && npm run build`.
- Charts: `helm lint chart -f agents/deploy_watcher/values.yaml`, `helm lint app/chart --set oidc.issuer=https://x --set oidc.clientId=a --set oidc.clientSecret.name=s`, `helm dependency build deploy && helm lint deploy -f deploy/values-example.yaml`.
- Images: `docker build --target agent|k8s-mcp|helm-mcp .` and `docker build app/`.
- End to end: `app/README.md` ("End to end", "The agent chain") — needs einfachllm, Keycloak and the stand-ins in `app/e2e/`.

All of the above is the gate before pushing; `.github/workflows/ci.yml` runs the unit tests and chart checks too.

## Conventions and gotchas

- Security decisions belong to the gateway and come from credentials only: the agent's own key or workload token, the person's exchanged token, the chain handle. Never derive rights from client input; never put a token into a prompt or the session history.
- A gateway call carries a chain handle **or** a person's token, never both (the gateway refuses it). `Gateway.headers` decides.
- Every value a tool server puts on a command line comes from a model: check it (`check_name`, `check_namespace`, allowlists) and put `--` before positional arguments. Refuse with `Refused` (an MCP `ToolError`) so the model reads the reason.
- A tool that may change something must not be marked read-only; the confirmation rule reads the annotations.
- An empty gateway allowlist means "all"; `provision.py` never writes one where it means "none".
- ADK refuses fetched agent cards over plain http off loopback; `chain.remote_agents` builds the card. Re-check that after an ADK upgrade.
- The app sends a person's token only to `AGENT_URL`'s origin and creates every A2A context id itself; keep both.
- No outside calls at runtime besides the gateway and the IdP (LiteLLM's price list is off: `LITELLM_LOCAL_MODEL_COST_MAP`).
- Charts: every pod non-root, read-only root, `drop: [ALL]`; only tool servers get a Kubernetes API token; a NetworkPolicy per component.

## Workflow, branch, commit

- Per task, a fresh branch off latest `origin/main` named `<feature|bugfix>/<short-kebab-summary>`.
- Set repo-local `git config user.name/user.email` to the human author before the first commit: never the agent identity on author or committer, no `Co-authored-by` or session trailers. If the harness asks for a session trailer, this file wins: never write that trailer.
- Every shell command uses absolute paths (`git -C`, absolute file paths).
- Patch scripts that edit by literal replacement assert each anchor matches once and save nothing until all matched.

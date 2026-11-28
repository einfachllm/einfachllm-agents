"""Ops assistant: talks with a person (through app/) and asks the deployment
watcher when a question needs a look at the cluster.

It has no Kubernetes tools of its own. A check is a send to the watcher
through the gateway's `/a2a/deploy-watcher`; the gateway runs it as an agent
chain for the person this assistant serves, so the watcher (chain-only) can do
no more than the assistant and that person may, and every call of the run is
attributed to the person.
"""

from einfachllm_agent import build_agent

INSTRUCTION = """
You help people who run applications on Kubernetes understand the state of
their deployments.

How you work:
- For anything about the current state of deployments, pods, restarts,
  rollouts, events or logs, ask the deploy_watcher agent. Give it one clear
  request: the namespace and what to check, e.g. "Check namespace shop for
  anything unusual" or "Why is deployment web in namespace shop not ready?".
- Never guess the state of the cluster; only the watcher can look.
- If the person does not name a namespace and you work in several, ask which.
- Explain the watcher's report in plain words: what is wrong, how sure it is,
  and the next step it suggests. Keep its evidence (reasons, counts, log
  lines); do not add findings it did not report.
- You and the watcher only read. If the person wants a change, say what
  should be changed and that someone with the rights has to do it.
- Answer in the language the person writes in.
"""

root_agent = build_agent(
    name="ops_assistant",
    description="Answers questions about Kubernetes deployments and asks the deployment watcher to check them.",
    instruction=INSTRUCTION,
    agents={  # the gateway's A2A agent id of the watcher
        "deploy-watcher": "Checks Kubernetes deployments, pods, events and logs in one namespace and "
        "reports anything unusual with evidence. Read-only. Send one request naming the namespace.",
    },
)

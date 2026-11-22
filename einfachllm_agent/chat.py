"""Talk to any agent in a terminal, with tool-call confirmations.

    python -m einfachllm_agent.chat agents.helm_agent
    python -m einfachllm_agent.chat agents.deploy_watcher --no "Check namespace demo."

Each extra argument is one user turn; without any it reads turns from stdin.
When the agent wants to run a call that needs confirmation, ADK pauses the run
and this asks you; `--yes` / `--no` answer automatically (scripted runs, a
scheduled check). `--user-token-file` serves the whole conversation on behalf
of the person whose access token the file holds (AGENT_DELEGATION, see
delegation.py). Exits 0, or 2 when a run raised an error or the person token
was refused.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys

from google.adk.runners import InMemoryRunner
from google.genai import types

from .delegation import DelegationError, default_delegation, on_behalf_of
from .loader import load_agent

CONFIRM = "adk_request_confirmation"


def _short(value, limit: int = 300) -> str:
    text = json.dumps(value, ensure_ascii=False)
    return text if len(text) <= limit else text[:limit] + "…"


def _print_event(agent_name: str, event) -> list:
    """Print what happened; return the confirmation requests in the event."""
    pending = []
    for part in (event.content.parts if event.content else None) or []:
        if part.function_call:
            fc = part.function_call
            if fc.name == CONFIRM:
                pending.append(fc)
                original = (fc.args or {}).get("originalFunctionCall", {})
                print(f"  ? confirm {original.get('name')}({_short(original.get('args'))})")
            else:
                print(f"  > {fc.name}({_short(fc.args)})")
        elif part.function_response:
            print(f"  < {part.function_response.name}: {_short(part.function_response.response)}")
        elif part.text and event.author == agent_name:
            print(f"\n{agent_name}: {part.text.strip()}\n")
    return pending


async def run(module: str, turns, answer: bool | None) -> int:
    agent = load_agent(module)
    runner = InMemoryRunner(agent=agent, app_name=agent.name)
    session = await runner.session_service.create_session(app_name=agent.name, user_id="local")
    print(f"session {session.id}")
    for turn in turns:
        print(f"\nyou: {turn}")
        message = types.Content(role="user", parts=[types.Part(text=turn)])
        while message is not None:
            pending = []
            async for event in runner.run_async(user_id="local", session_id=session.id, new_message=message):
                if event.error_code:
                    print(f"  ! error {event.error_code}: {event.error_message}", file=sys.stderr)
                    return 2
                pending += _print_event(agent.name, event)
            message = None
            if pending:
                parts = []
                for fc in pending:
                    if answer is None:
                        ok = input("  run it for real? [y/N] ").strip().lower() in ("y", "yes", "j", "ja")
                    else:
                        ok = answer
                        print(f"  ! {'confirmed' if ok else 'declined'} (flag)")
                    parts.append(types.Part(function_response=types.FunctionResponse(
                        id=fc.id, name=CONFIRM, response={"confirmed": ok})))
                message = types.Content(role="user", parts=parts)
    return 0


def main() -> None:
    ap = argparse.ArgumentParser(prog="python -m einfachllm_agent.chat")
    ap.add_argument("module", help="agent module, e.g. agents.helm_agent")
    ap.add_argument("turns", nargs="*")
    group = ap.add_mutually_exclusive_group()
    group.add_argument("--yes", action="store_true", help="confirm every call that asks")
    group.add_argument("--no", action="store_true", help="decline every call that asks")
    ap.add_argument("--user-token-file", help="act on behalf of the person whose access token this file holds")
    args = ap.parse_args()
    turns = args.turns or (line.strip() for line in sys.stdin if line.strip())
    answer = True if args.yes else False if args.no else None
    subject = None
    if args.user_token_file:
        with open(args.user_token_file, encoding="utf-8") as f:
            subject = f.read().strip()
    sys.exit(asyncio.run(_main(args.module, turns, answer, subject)))


async def _main(module, turns, answer, subject) -> int:
    if subject is not None:
        try:
            await default_delegation().exchange(subject)  # refuse up front, like the A2A middleware
        except DelegationError as e:
            print(f"  ! person token refused: {e}", file=sys.stderr)
            return 2
    with on_behalf_of(subject):
        try:
            return await run(module, turns, answer)
        except DelegationError as e:
            print(f"  ! {e}", file=sys.stderr)
            return 2


if __name__ == "__main__":
    main()

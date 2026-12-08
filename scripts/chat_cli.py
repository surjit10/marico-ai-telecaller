"""Talk to the agent in the terminal, typing as the retailer.

Run:  .venv/bin/python scripts/chat_cli.py R064
Commands: /cart  /brief  /state  /hangup  /quit
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import config  # noqa: E402
from app.agent import Agent  # noqa: E402
from app.llm import LLMError  # noqa: E402


def show_trace(turn) -> None:
    for t in turn.tool_trace:
        res = t["result"]
        flag = "ok" if res.get("ok") else f"ERR {res.get('error')}"
        print(f"    [tool] {t['tool']}({json.dumps(t['args'], ensure_ascii=False)}) -> {flag}  ({t['ms']} ms)")
    if turn.error:
        print(f"    [warn] {turn.error}")


def main() -> None:
    rid = (sys.argv[1] if len(sys.argv) > 1 else "R064").upper()
    try:
        agent = Agent(rid)
    except LLMError as exc:
        print(f"LLM not configured: {exc}")
        sys.exit(1)
    r = agent.session.retailer
    print(f"=== Call {agent.session.call_id} -> {rid} {r['name']} ({r['city']}, {r['language']}) "
          f"via {agent.llm.provider}:{agent.llm.model} | sim date {config.SIM_DATE} ===")
    turn = agent.start()
    if turn.error:
        print(f"Call not placed: {turn.error}")
        return
    print(f"\nAGENT: {turn.text}")
    while not agent.session.ended:
        try:
            said = input("\nYOU (retailer): ")
        except (EOFError, KeyboardInterrupt):
            said = "/hangup"
        cmd = said.strip().lower()
        if cmd in ("/quit", "/hangup"):
            print(json.dumps(agent.hangup(), indent=2, ensure_ascii=False))
            break
        if cmd == "/cart":
            print(json.dumps(agent.session.snapshot()["cart"], indent=2, ensure_ascii=False)); continue
        if cmd == "/state":
            print(json.dumps(agent.session.snapshot(), indent=2, ensure_ascii=False)); continue
        if cmd == "/brief":
            print(json.dumps(agent.session.brief, indent=2, ensure_ascii=False)); continue
        turn = agent.respond(said)
        show_trace(turn)
        print(f"\nAGENT: {turn.text}   ({turn.latency_ms} ms)")
    s = agent.session.snapshot()
    print(f"\n=== Call ended: outcome={s['outcome']} order={s['order_id']} tasks={s['tasks']} "
          f"tokens={agent.totals} ===")
    print(f"Log: outputs/call_logs/{agent.session.call_id}.jsonl")


if __name__ == "__main__":
    main()

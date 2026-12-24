"""The pre-tool hook: one process per tool call, JSON on stdin, verdict on stdout.

    hook.py --agent claude|codex|opencode --run run_… [--home DIR]

It can only tighten. An allowed call prints nothing, so the agent's own
rules, classifier and sandbox still decide. Agents let a call run when
their hook crashes, so every failure here exits 2 with a reason, which
all of them read as a block.
"""

from __future__ import annotations

import os
import sys


def fail(reason: str) -> None:
    sys.stderr.write(f"Morpheus denied this call (guard_error): {reason}\n")
    sys.stderr.flush()
    os._exit(2)


def main() -> None:
    import json
    import signal
    import time
    from pathlib import Path

    sys.path.append(str(Path(__file__).resolve().parent.parent))  # last, so no file there can pose as a standard module
    from guard.runs import ALLOW, ASK, RunStore, decide

    argv = sys.argv[1:]
    opts = dict(zip(argv[::2], argv[1::2]))
    agent = opts.get("--agent", "")
    if agent not in ("claude", "codex", "opencode"):
        fail(f"unknown agent {agent!r}")
    # Well under every agent's own limit: their timeout means "run it"
    signal.signal(signal.SIGALRM, lambda *_: fail("no decision within 10 s"))
    signal.alarm(10)

    home = opts.get("--home")
    run_id = opts.get("--run", "")
    store = RunStore(Path(home) if home else None)
    event = json.loads(sys.stdin.buffer.read())
    if event.get("hook_event_name") == "SessionStart":
        # Proof for the launcher that this agent really runs the guard
        store.append(run_id, {"v": 1, "event": "attached", "at": time.time(), "agent": agent,
                              "session_id": event.get("session_id"), "model": event.get("model")})
        return
    call = {
        "agent": agent,
        "tool": event["tool_name"],
        "input": event.get("tool_input") if isinstance(event.get("tool_input"), dict) else {"input": event.get("tool_input")},
        "cwd": event.get("cwd"),
        "session_id": event.get("session_id"),
        "subagent_id": event.get("agent_id"),
        "tool_call_id": event.get("tool_use_id"),
        "model": event.get("model"),
        # Codex runs a call whose hook answers "ask"; OpenCode has no such answer
        "can_ask": agent == "claude",
    }
    decision = decide(store, run_id, call)
    if decision.outcome == ALLOW:
        return
    sys.stdout.write(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "ask" if decision.outcome == ASK else "deny",
        "permissionDecisionReason": decision.message(run_id),
    }}))
    sys.stdout.flush()


if __name__ == "__main__":
    try:
        main()
    except BaseException as exc:  # including SystemExit and KeyboardInterrupt
        fail(f"{type(exc).__name__}: {exc}")

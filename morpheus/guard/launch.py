"""Starts one agent process under a run grant.

The guard is attached to that process only: nothing is written to any
agent's configuration, so stopping to use Morpheus means stopping to type
``morpheus run``.

Agents may skip a hook without a word (Codex does for one it does not
trust; Claude Code does under ``disableAllHooks``). So the hook reports in
at session start, and an unattended agent that has not reported is stopped.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import signal
import subprocess
import sys
import time
from pathlib import Path

from guard.runs import Grant, GrantError, RunStore

HERE = Path(__file__).resolve().parent
ATTACH_SECONDS = 45
UNGUARDED = 3


def _python() -> str:
    return sys.executable or "python3"


def hook_command(agent: str, grant: Grant, store: RunStore) -> str:
    """``|| exit 2`` turns a missing or crashing interpreter into a block."""
    argv = [_python(), "-I", "-S", str(HERE / "hook.py"), "--agent", agent, "--run", grant.run_id, "--home", str(store.root)]
    return f"{shlex.join(argv)} || {{ echo 'Morpheus guard did not run' >&2; exit 2; }}"


def _claude(argv: list[str], grant: Grant, store: RunStore, env: dict) -> list[str]:
    if any(a == "--settings" or a.startswith("--settings=") for a in argv):
        raise GrantError("conflicting_option", "claude --settings is used by the guard; put your settings in a file it already reads")
    for flag in ("--bare", "--safe-mode"):
        if flag in argv:
            raise GrantError("conflicting_option", f"claude {flag} switches hooks off")
    for name in ("CLAUDE_CODE_SIMPLE", "CLAUDE_CODE_SAFE_MODE"):
        env.pop(name, None)  # either would switch hooks off
    hook = {"type": "command", "command": hook_command("claude", grant, store), "timeout": 20, "onFailure": "block"}
    settings = {"hooks": {"PreToolUse": [{"matcher": "*", "hooks": [hook]}],
                          "SessionStart": [{"hooks": [{**{k: hook[k] for k in ("type", "command", "timeout")}}]}]}}
    return [argv[0], "--settings", json.dumps(settings), *argv[1:]]


def _codex_other_hooks(cwd: str) -> list[str]:
    home = Path(os.environ.get("CODEX_HOME") or "~/.codex").expanduser()
    found = [str(p) for p in (home / "hooks.json", Path("/etc/codex/hooks.json")) if p.exists()]
    configs = [home / "config.toml", Path("/etc/codex/config.toml")]
    for d in (Path(cwd), *Path(cwd).parents):
        found += [str(d / ".codex/hooks.json")] if d / ".codex" != home and (d / ".codex/hooks.json").exists() else []
        configs.append(d / ".codex/config.toml")
    for path in configs:
        try:
            # Python 3.10 has no TOML parser, so any line with such a key counts
            if any(re.search(r"(?<![\w-])hooks(?![\w-])", line.split("#")[0]) for line in path.read_text().splitlines()):
                found.append(str(path))
        except OSError:
            continue
    found += [str(p) for p in (home / "plugins").rglob("hooks.json")] if (home / "plugins").is_dir() else []
    return sorted(set(found))


def _codex(argv: list[str], grant: Grant, store: RunStore, env: dict) -> list[str]:
    if any(re.match(r"-C|--cd\b", a) for a in argv):
        raise GrantError("conflicting_option", "start in the project folder, or name it with morpheus --cwd; codex -C would move the agent out of it")
    settings = [b for a, b in zip(argv, [*argv[1:], ""]) if a in ("-c", "--config", "--disable")] + [a for a in argv if a.startswith(("-c", "--config=", "--disable="))]
    if any(re.search(r"\b(?:hooks|features)\b", x) for x in settings):
        raise GrantError("conflicting_option", "codex options that change hooks would switch the guard off")
    # The flag that lets this hook run lets every other hook run too, a
    # repository's included. So it is only used where there is no other.
    others = _codex_other_hooks(grant.cwd)
    if others:
        raise GrantError("other_codex_hooks", "Codex would also run, untrusted, the hooks in " + ", ".join(others))
    command = json.dumps(hook_command("codex", grant, store))
    handler = f'{{type="command",command={command},timeout=20,onFailure="block"}}'
    start = f'{{type="command",command={command},timeout=20}}'
    return [argv[0], "--dangerously-bypass-hook-trust",
            "-c", f'hooks.PreToolUse=[{{matcher=".*",hooks=[{handler}]}}]',
            "-c", f"hooks.SessionStart=[{{hooks=[{start}]}}]", *argv[1:]]


def _opencode(argv: list[str], grant: Grant, store: RunStore, env: dict) -> list[str]:
    if any(a == "--server" or a.startswith("--server=") for a in argv):
        raise GrantError("conflicting_option", "opencode --server runs the tools in a process the guard is not in")
    try:
        config = json.loads(env.get("OPENCODE_CONFIG_CONTENT") or "{}")
    except ValueError:
        raise GrantError("conflicting_option", "OPENCODE_CONFIG_CONTENT is set and is not plain JSON") from None
    config["plugins"] = [*config.get("plugins", []), str(HERE / "opencode")]
    env["OPENCODE_CONFIG_CONTENT"] = json.dumps(config)
    env["MORPHEUS_OPENCODE"] = json.dumps([_python(), str(HERE / "hook.py"), grant.run_id, str(store.root), grant.cwd])
    # Without it the background service, started earlier and unguarded, runs the tools
    end = argv.index("--") if "--" in argv else len(argv)
    return argv if "--standalone" in argv[:end] else [*argv[:end], "--standalone", *argv[end:]]


_AGENTS = {"claude": _claude, "codex": _codex, "opencode": _opencode}
_UNATTENDED = {"claude": {"-p", "--print"}, "codex": {"exec", "e", "review"}, "opencode": {"run"}}


def agent_of(argv: list[str]) -> str:
    name = Path(argv[0]).name if argv else ""
    if name not in _AGENTS:
        raise GrantError("unsupported_agent", f"{name or 'no command'} (supported: {', '.join(_AGENTS)})")
    return name


def is_unattended(argv: list[str]) -> bool:
    """Nobody can answer a prompt in this process."""
    agent = agent_of(argv)
    return any(a in _UNATTENDED[agent] for a in argv[1:]) or not sys.stdin.isatty()


def attached(store: RunStore, run_id: str) -> bool:
    return any(d.get("event") == "attached" for d in store.decisions(run_id))


def launch(argv: list[str], grant: Grant, store: RunStore, attach_seconds: float = ATTACH_SECONDS) -> int:
    """Run the agent to its end and revoke the grant, however it ended."""
    env = dict(os.environ, MORPHEUS_RUN=grant.run_id)
    child = None
    try:
        command = _AGENTS[agent_of(argv)](list(argv), grant, store, env)
        child = subprocess.Popen(command, env=env, cwd=grant.cwd)
        # The agent handles Ctrl-C itself; a stop request is passed on
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        for stop in (signal.SIGTERM, signal.SIGHUP):
            signal.signal(stop, lambda *_: child.terminate())
        unattended = is_unattended(argv)
        deadline = time.monotonic() + attach_seconds
        seen = warned = False
        while True:
            try:
                code = child.wait(timeout=None if seen else 0.5)
                break
            except subprocess.TimeoutExpired:
                seen = attached(store, grant.run_id)
                if not seen and not unattended and not warned and time.monotonic() > deadline:
                    warned = True
                    print("\r\nmorpheus: the hook has not reported in. This session may NOT be guarded.\r", file=sys.stderr)
                if not seen and unattended and time.monotonic() > deadline:
                    child.terminate()
                    try:
                        child.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        child.kill()
                        child.wait()
                    print("morpheus: stopped the agent, because its hook never reported in. It ran without a guard "
                          f"for up to {attach_seconds:.0f} s.", file=sys.stderr)
                    return UNGUARDED
        if not attached(store, grant.run_id):
            print(f"morpheus: the hook never reported in, so this run was NOT guarded. The agent ended with {code}.", file=sys.stderr)
            return UNGUARDED
        return code if code >= 0 else 128 - code
    finally:
        if child is not None and child.poll() is None:
            child.kill()
        store.revoke(grant.run_id)

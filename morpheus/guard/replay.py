"""Asks what a grant would have decided about calls that already happened.

Reads the agents' own session files (Claude Code, Codex) or a run's
decision log. Nothing is executed and nothing is written.

It answers "which recorded calls would get which verdict". It cannot say
what an agent would have done after a denial: every later call in the
record followed from the original outcome.
"""

from __future__ import annotations

import collections
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator

from guard.actions import Action
from guard.runs import ALLOW, DENY, Decision, build_authority, judge, redact, resolve


@dataclass
class Call:
    session: str
    cwd: str
    tool: str
    input: dict
    # Already resolved, when the record is a decision log
    actions: list[Action] | None = None
    text: str = ""
    # Resumed and forked sessions copy earlier calls into a new file
    key: str = ""


_CODEX_NESTED = re.compile(r"""tools\.exec_command\(\s*(\{.*?\})\s*\)""", re.S)
_CODEX_CMD = re.compile(r"""["']?cmd["']?\s*:\s*("(?:[^"\\]|\\.)*")""")
_CODEX_DIR = re.compile(r"""["']?workdir["']?\s*:\s*("(?:[^"\\]|\\.)*")""")


def read_file(path: Path) -> Iterator[Call]:
    seen: set[str] = set()
    session, cwd = path.stem, "/"
    fallback: list[Call] = []
    precise = False
    with open(path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if not isinstance(entry, dict):
                continue
            if "decision_id" in entry:
                acts = [Action(a["capability"], a.get("resource")) for a in entry.get("actions") or []]
                yield Call(entry["run_id"], entry.get("cwd") or "/", entry.get("tool") or "", {}, acts, entry.get("summary", ""), entry["decision_id"])
                continue
            payload = entry.get("payload")
            if isinstance(payload, dict):
                if entry.get("type") == "session_meta":
                    session, cwd = payload.get("id", session), payload.get("cwd", cwd)
                elif entry.get("type") == "turn_context":
                    cwd = payload.get("cwd", cwd)
                elif payload.get("type") == "item_completed":
                    call = _codex_item(payload.get("item") or {}, session, cwd)
                    if call:
                        call.key = str((payload.get("item") or {}).get("id") or "")
                        precise = True
                        yield call
                elif payload.get("type") in ("custom_tool_call", "function_call"):
                    for n, call in enumerate(_codex_call(payload, session, cwd)):
                        call.key = f"{payload.get('call_id')}#{n}"
                        fallback.append(call)
                continue
            message = entry.get("message")
            if isinstance(message, dict) and isinstance(message.get("content"), list):
                for block in message["content"]:
                    if isinstance(block, dict) and block.get("type") == "tool_use" and block.get("id") not in seen:
                        seen.add(block.get("id"))
                        yield Call(entry.get("sessionId") or session, entry.get("cwd") or cwd, block.get("name") or "", block.get("input") or {}, key=block.get("id") or "")
    # Older Codex files have no item records; read the program text instead
    if not precise:
        yield from fallback


def _codex_item(item: dict, session: str, cwd: str) -> Call | None:
    kind = item.get("type")
    if kind == "CommandExecution":
        where = re.sub(r"^file://", "", item.get("cwd") or cwd)
        return Call(session, where, "Bash", {"command": item.get("command") or []})
    if kind == "FileChange":
        lines = [f"*** {'Delete' if (c or {}).get('type') == 'delete' else 'Update'} File: {p}" for p, c in (item.get("changes") or {}).items()]
        return Call(session, cwd, "apply_patch", {"command": "\n".join(lines)})
    if kind == "McpToolCall":
        return Call(session, cwd, f"mcp__{item.get('server')}__{item.get('tool')}", {})
    if kind == "WebSearch":
        return Call(session, cwd, "WebSearch", {})
    return None


def _codex_call(payload: dict, session: str, cwd: str) -> list[Call]:
    name, raw = payload.get("name"), payload.get("input") or payload.get("arguments") or ""
    if name == "exec":
        out = []
        for m in _CODEX_NESTED.finditer(raw):
            cmd, where = _CODEX_CMD.search(m.group(1)), _CODEX_DIR.search(m.group(1))
            command, place = None, cwd
            try:
                command = json.loads(cmd.group(1)) if cmd else None
                place = json.loads(where.group(1)) if where else cwd
            except ValueError:
                pass
            out.append(Call(session, place, "Bash", {"command": command if command is not None else 'eval "$unreadable"'}))
        return out
    if name == "apply_patch":
        return [Call(session, cwd, "apply_patch", {"command": raw})]
    try:
        args = json.loads(raw) if raw else {}
    except ValueError:
        args = {}
    return [Call(session, args.get("workdir") or cwd, name or "", args if isinstance(args, dict) else {})]


def session_files(paths: list[str]) -> list[Path]:
    """The given files and folders; by default everything both agents have kept."""
    roots = [Path(p).expanduser() for p in paths] or [Path("~/.claude/projects").expanduser(), Path("~/.codex/sessions").expanduser()]
    files: list[Path] = []
    for root in roots:
        files += [root] if root.is_file() else sorted(root.rglob("*.jsonl"))
    return files


def _judge_file(job: tuple[Path, dict, list[str], list[str]]) -> tuple[list[tuple], int]:
    path, profile, allow, deny = job
    rows = []
    authorities: dict[str, object] = {}
    homes: dict[str, str] = {}
    try:
        for call in read_file(path):
            # A run is scoped to the folder it started in
            home = homes.setdefault(call.session, call.cwd)
            if home not in authorities:
                authorities[home] = build_authority(profile, home, None, allow=allow, deny=deny)
            try:
                actions = call.actions if call.actions is not None else resolve(call.tool, call.input, call.cwd)
                d = judge(authorities[home], actions)  # type: ignore[arg-type]
            except Exception:  # denied, as the live hook would
                actions, d = [], Decision(DENY, "guard_error", [])
            what = d.decisive
            text = call.text or str(call.input.get("command") or call.input.get("file_path") or "")
            rows.append((call.key, call.session, call.tool, d.outcome, d.reason, what.capability if what else "", what.resource if what else None,
                         "" if d.outcome == ALLOW else redact(text)[:300], [a.capability for a in actions]))
    except Exception:  # one damaged file must not stop the others
        return rows, 1
    return rows, 0


def replay(files: list[Path], profile: dict, allow: list[str] | None = None, deny: list[str] | None = None, workers: int | None = None) -> dict:
    """Verdict counts, and every call that was not simply allowed."""
    jobs = [(f, profile, allow or [], deny or []) for f in files]
    workers = min(8, os.cpu_count() or 1) if workers is None else workers
    if workers > 1 and len(jobs) > 8:
        from multiprocessing import Pool
        with Pool(workers) as pool:
            parts = pool.map(_judge_file, jobs, chunksize=8)
    else:
        parts = [_judge_file(j) for j in jobs]
    out: dict = {"calls": 0, "sessions": 0, "unreadable_files": sum(p[1] for p in parts), "outcomes": collections.Counter(),
                 "capabilities": collections.Counter(), "stopped_by": collections.Counter(), "stopped": []}
    sessions, stopped = set(), set()
    seen: set[str] = set()
    for rows, _ in parts:
        for key, session, tool, outcome, reason, capability, resource, text, caps in rows:
            if key in seen:
                continue
            if key:
                seen.add(key)
            out["calls"] += 1
            sessions.add(session)
            out["outcomes"][outcome] += 1
            out["capabilities"].update(set(caps))
            if outcome != ALLOW:
                stopped.add(session)
                out["stopped_by"][f"{capability} ({reason})"] += 1
                out["stopped"].append({"session": session, "tool": tool, "outcome": outcome, "reason": reason,
                                       "capability": capability, "resource": resource, "text": text})
    out["sessions"], out["sessions_stopped"] = len(sessions), len(stopped)
    return out

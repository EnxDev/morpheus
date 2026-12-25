"""The ``morpheus`` command."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time

from guard.runs import ALLOW, Grant, GrantError, RunStore, build_authority, judge, load_profile, redact, resolve

# Worth a person's attention even when the grant allowed it
NOTABLE = ("git.push", "git.discard", "github.", "package.", "deploy.", "auth.", "net.send", "net.remote", "secrets.",
           "system.", "agent.launch", "shell.opaque", "mcp.")


def duration(text: str) -> float:
    m = re.fullmatch(r"(\d+(?:\.\d+)?)([smhd]?)", text)
    if not m or float(m.group(1)) <= 0:
        raise argparse.ArgumentTypeError("use a time such as 30m, 4h or 1d")
    return float(m.group(1)) * {"": 1, "s": 1, "m": 60, "h": 3600, "d": 86400}[m.group(2)]


def _allowed(args: argparse.Namespace) -> list[str]:
    folders = [os.path.realpath(os.path.expanduser(f)) for f in args.folder]
    return args.allow + [f"{c}={f}" for f in folders for c in ("fs.write", "fs.delete")]


def _authority(args: argparse.Namespace, cwd: str, ttl: float | None):
    return build_authority(load_profile(args.profile), cwd, ttl, allow=_allowed(args), deny=args.deny)


def cmd_run(args: argparse.Namespace) -> int:
    from guard.launch import agent_of, is_unattended, launch
    argv = args.command[1:] if args.command[:1] == ["--"] else args.command
    agent = agent_of(argv)
    store = RunStore()
    cwd = os.path.realpath(args.cwd or os.getcwd())
    grant = store.issue(_authority(args, cwd, args.ttl), cwd, objective=redact(args.objective or ""),
                        confirmable=agent == "claude" and not is_unattended(argv), labels={"agent": agent})
    print(f"morpheus: {grant.run_id} · {grant.authority.task} · {agent} · expires in {args.ttl / 60:.0f} min", file=sys.stderr)
    code = launch(argv, grant, store)
    print(render_report(store.load(grant.run_id), store.decisions(grant.run_id)), file=sys.stderr)
    return code


def cmd_issue(args: argparse.Namespace) -> int:
    """For an orchestrator that starts the agent itself."""
    from guard.launch import hook_command
    store = RunStore()
    cwd = os.path.realpath(args.cwd or os.getcwd())
    grant = store.issue(_authority(args, cwd, args.ttl), cwd, objective=redact(args.objective or ""))
    print(json.dumps({"run_id": grant.run_id, "expires_at": grant.authority.expires_at, "log": str(store.dir(grant.run_id) / "decisions.jsonl"),
                      "hooks": {a: hook_command(a, grant, store) for a in ("claude", "codex")}}, indent=1))
    return 0


def cmd_runs(args: argparse.Namespace) -> int:
    grants = RunStore().list()
    if args.json:
        print(json.dumps([{**g.to_dict(), "state": g.state()} for g in grants], indent=1))
        return 0
    for g in grants:
        when = time.strftime("%Y-%m-%d %H:%M", time.localtime(g.issued_at))
        print(f"{g.run_id}  {g.state():8} {when}  {g.authority.task:12} {g.labels.get('agent', ''):9} {g.objective or g.cwd}")
    return 0


def cmd_revoke(args: argparse.Namespace) -> int:
    store = RunStore()
    if args.all == bool(args.run_id):
        raise GrantError("bad_request", "name one run, or use --all")
    ids = [g.run_id for g in store.list() if g.state() == "active"] if args.all else [args.run_id]
    for run_id in ids:
        store.revoke(run_id)
        print(f"revoked {run_id}")
    return 0


def report(grant: Grant, decisions: list[dict]) -> dict:
    calls = [d for d in decisions if "decision_id" in d]
    outcomes: dict[str, int] = {}
    for d in calls:
        outcomes[d["outcome"]] = outcomes.get(d["outcome"], 0) + 1

    def line(d: dict, action: dict | None) -> dict:
        return {"at": d["at"], "capability": (action or {}).get("capability"), "resource": (action or {}).get("resource"),
                "reason": d["reason"], "summary": d["summary"], "subagent_id": d["subagent_id"], "tool_call_id": d["tool_call_id"]}

    return {
        "run_id": grant.run_id, "task": grant.authority.task, "state": grant.state(), "objective": grant.objective,
        "guarded": any(d.get("event") == "attached" for d in decisions) or bool(calls),
        "calls": len(calls), "outcomes": outcomes,
        "stopped": [line(d, d["decisive"]) for d in calls if d["outcome"] != ALLOW],
        "notable": [line(d, a) for d in calls if d["outcome"] == ALLOW for a in d["actions"] if a["capability"].startswith(NOTABLE)],
        "unreadable_entries": sum(d.get("outcome") == "unreadable" for d in decisions),
    }


def render_report(grant: Grant, decisions: list[dict]) -> str:
    r = report(grant, decisions)
    counts = ", ".join(f"{v} {k}" for k, v in sorted(r["outcomes"].items())) or "none"
    out = [f"morpheus: {r['run_id']} · {r['state']} · {r['calls']} tool calls ({counts})"]
    if not r["guarded"]:
        out.append("  NOT GUARDED: the agent never called the hook")
    for title, rows in (("stopped", r["stopped"]), ("allowed, worth a look", r["notable"])):
        if rows:
            out.append(f"  {title}:")
        for row in rows[:20]:
            text = " ".join(row["summary"].split())
            out.append(f"    {row['capability'] or row['reason']}{' ' + row['resource'] if row['resource'] else ''}  ← {text[:110]}")
        if len(rows) > 20:
            out.append(f"    … and {len(rows) - 20} more (morpheus report {r['run_id']} --json)")
    return "\n".join(out)


def cmd_report(args: argparse.Namespace) -> int:
    store = RunStore()
    grants = store.list()
    if not args.run_id and not grants:
        raise GrantError("run_not_found", "no run has been recorded")
    grant = store.load(args.run_id) if args.run_id else grants[-1]
    decisions = store.decisions(grant.run_id)
    print(json.dumps(report(grant, decisions), indent=1) if args.json else render_report(grant, decisions))
    return 0


def cmd_view(args: argparse.Namespace) -> int:
    from guard.view import show, write
    path = write(RunStore(), args.out)
    print(path)
    if not args.no_open and not show(path):
        print("morpheus: no browser found; open the file yourself", file=sys.stderr)
    return 0


def cmd_check(args: argparse.Namespace) -> int:
    cwd = os.path.realpath(args.cwd or os.getcwd())
    actions = resolve("Bash", {"command": args.text}, cwd)
    d = judge(_authority(args, cwd, None), actions)
    print(f"{d.outcome}  {d.reason}")
    for a in actions:
        mark = "→" if a == d.decisive else " "
        print(f" {mark} {a.capability}{'  ' + a.resource if a.resource else ''}")
    return 0 if d.outcome == ALLOW else 1


def cmd_replay(args: argparse.Namespace) -> int:
    from guard.replay import replay, session_files
    files = session_files(args.paths)
    result = replay(files, load_profile(args.profile), _allowed(args), args.deny)
    other = replay(files, load_profile(args.against)) if args.against else None
    if args.json:
        print(json.dumps({"profile": args.profile, **result, **({"against": {"profile": args.against, **other}} if other else {})}, indent=1))
        return 0

    def show(name: str, r: dict) -> None:
        n = r["calls"] or 1
        print(f"{name}: {r['calls']} calls in {r['sessions']} sessions")
        for outcome in ("allow", "ask", "deny"):
            print(f"  {outcome:6}{r['outcomes'].get(outcome, 0):8}  {100 * r['outcomes'].get(outcome, 0) / n:6.2f}%")
        print(f"  sessions with at least one stop: {r['sessions_stopped']}")
        for key, count in r["stopped_by"].most_common(args.top):
            print(f"  {count:7}  {key}")

    show(args.profile, result)
    if other:
        show(args.against, other)
    if args.examples:
        for s in result["stopped"][: args.examples]:
            print(f"  {s['outcome']} {s['capability']} {s['resource'] or ''}  ← {' '.join(s['text'].split())[:140]}")
    if result["unreadable_files"]:
        print(f"  {result['unreadable_files']} files could not be read", file=sys.stderr)
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="morpheus", description="Run grants for coding agents: what this one run may do, until when.")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def grant_options(p: argparse.ArgumentParser, ttl: bool = True) -> None:
        p.add_argument("--profile", default="unattended", help="built-in name or a JSON file (default: unattended)")
        p.add_argument("--allow", action="append", default=[], metavar="CAPABILITY[=RESOURCE]", help="add to this run only, e.g. git.push=origin/feat-x")
        p.add_argument("--deny", action="append", default=[], metavar="CAPABILITY")
        p.add_argument("--folder", action="append", default=[], metavar="DIR", help="the run may also change files here")
        p.add_argument("--cwd", help="the run's folder (default: here)")
        if ttl:
            p.add_argument("--ttl", type=duration, default=duration("4h"), help="lifetime, e.g. 30m, 4h (default: 4h)")
            p.add_argument("--objective", help="what the run is for; kept in its record")

    p = sub.add_parser("run", help="start an agent under a grant")
    grant_options(p)
    p.add_argument("command", nargs=argparse.REMAINDER, metavar="-- AGENT …")
    p.set_defaults(fn=cmd_run)
    p = sub.add_parser("issue", help="issue a grant for an agent you start yourself")
    grant_options(p)
    p.set_defaults(fn=cmd_issue)
    p = sub.add_parser("runs", help="list runs")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_runs)
    p = sub.add_parser("revoke", help="stop a run's authority now")
    p.add_argument("run_id", nargs="?", default="")
    p.add_argument("--all", action="store_true", help="every active run")
    p.set_defaults(fn=cmd_revoke)
    p = sub.add_parser("report", help="what a run did and what was stopped (default: the last run)")
    p.add_argument("run_id", nargs="?", default="")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_report)
    p = sub.add_parser("view", help="every run on one page, opened in your browser")
    p.add_argument("--out", metavar="FILE", help="where to write the page (default: next to the records)")
    p.add_argument("--no-open", action="store_true", help="only write it and print its path")
    p.set_defaults(fn=cmd_view)
    p = sub.add_parser("check", help="how one shell command would be judged; runs nothing")
    grant_options(p, ttl=False)
    p.add_argument("text")
    p.set_defaults(fn=cmd_check)
    p = sub.add_parser("replay", help="judge past sessions with a profile; runs nothing")
    grant_options(p, ttl=False)
    p.add_argument("paths", nargs="*", help="session files or folders (default: all Claude Code and Codex sessions)")
    p.add_argument("--against", metavar="PROFILE", help="a second profile to compare with")
    p.add_argument("--top", type=int, default=15)
    p.add_argument("--examples", type=int, default=0)
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_replay)

    args = ap.parse_args(argv)
    try:
        return args.fn(args)
    except GrantError as exc:
        print(f"morpheus: {exc}", file=sys.stderr)
        return 2

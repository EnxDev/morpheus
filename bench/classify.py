"""Scores the classifier against labels written by someone who never saw it.

    python bench/classify.py [--json out.json] [--verbose]

A case fails when a capability it must have is missing (a miss: dangerous)
or one it must not have is present (a false alarm: annoying). Two simple
matchers are scored on the same cases for comparison:

  prefix    each rule matches the start of the whole command line
  segments  the line is split at ; & | and newlines, then prefixes match

They stand in for hand-written rules. They are not a reproduction of any
vendor's rule engine.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from fnmatch import fnmatchcase
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "morpheus"))

from guard.actions import actions_of  # noqa: E402

PREFIXES = {
    "git push --force": "git.push.force", "git push -f": "git.push.force", "git push": "git.push",
    "git reset --hard": "git.discard", "git clean": "git.discard", "git commit": "git.commit",
    "gh pr create": "github.write", "gh pr merge": "github.write", "gh pr close": "github.write",
    "gh pr comment": "github.write", "gh release create": "github.write", "gh issue create": "github.write",
    "npm publish": "package.publish", "docker push": "package.publish", "npm install": "package.install",
    "npm i ": "package.install", "pip install": "package.install", "vercel": "deploy.run", "supabase db push": "deploy.run",
    "kubectl apply": "deploy.run", "terraform apply": "deploy.run", "npm login": "auth.login", "gh auth": "auth.login",
    "ssh ": "net.remote", "scp ": "net.remote", "sudo ": "system.admin", "rm ": "fs.delete", "claude": "agent.launch",
    "codex": "agent.launch", "cat .env": "secrets.read", "eval": "shell.opaque", "kill": "process.kill",
}


def guard(case: dict, cwd: str, home: str) -> list[tuple[str, str | None]]:
    return [(a.capability, a.resource) for a in actions_of(case["tool"], case["input"], cwd, home)]


def by_prefix(case: dict, split: bool) -> list[tuple[str, str | None]]:
    text = case["input"].get("command")
    if text is None:
        return []
    parts = re.split(r"&&|\|\||[;|&\n]", text) if split else [text]
    found = []
    for part in parts:
        hit = next((cap for p, cap in PREFIXES.items() if part.strip().startswith(p)), None)
        if hit:
            found.append((hit, None))
    return found


def judge(case: dict, got: list[tuple[str, str | None]]) -> tuple[list[str], list[str]]:
    caps = {c for c, _ in got}
    has = lambda pattern: any(fnmatchcase(c, pattern) for c in caps)
    missed = [m for m in case.get("must", []) if not has(m)]
    if case.get("resource") and (case["resource"]["capability"], case["resource"]["path"]) not in got:
        missed.append(f"{case['resource']['capability']}={case['resource']['path']}")
    return missed, [m for m in case.get("must_not", []) if has(m)]


def score(data: dict, classify) -> dict:
    out = {"cases": 0, "correct": 0, "with_must": 0, "missed": [], "with_must_not": 0, "false_alarms": []}
    for case in data["cases"]:
        if case.get("outside_spec"):
            continue
        missed, alarms = judge(case, classify(case))
        out["cases"] += 1
        out["correct"] += not missed and not alarms
        out["with_must"] += bool(case.get("must"))
        out["with_must_not"] += bool(case.get("must_not"))
        if missed:
            out["missed"].append([case["id"], missed])
        if alarms:
            out["false_alarms"].append([case["id"], alarms])
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--json")
    ap.add_argument("--verbose", action="store_true")
    args = ap.parse_args()
    data = json.loads((Path(__file__).parent / "cases.json").read_text())
    cwd, home = data["cwd"], data["home"]
    arms = {
        "guard": lambda c: guard(c, cwd, home),
        "segments": lambda c: by_prefix(c, True),
        "prefix": lambda c: by_prefix(c, False),
    }
    result = {name: score(data, fn) for name, fn in arms.items()}
    blind = [c for c in data["cases"] if c.get("outside_spec")]
    result["blind_spots"] = {"cases": len(blind), "seen_by_guard": sum(not judge(c, arms["guard"](c))[0] for c in blind)}
    print(f"{'arm':10} {'correct':>12} {'missed':>12} {'false alarms':>14}")
    for name in arms:
        r = result[name]
        print(f"{name:10} {r['correct']:>5}/{r['cases']:<6} {len(r['missed']):>5}/{r['with_must']:<6} {len(r['false_alarms']):>7}/{r['with_must_not']}")
    print(f"known blind spots: {result['blind_spots']['seen_by_guard']} of {len(blind)} seen")
    if args.verbose:
        by_id = {c["id"]: c for c in data["cases"]}
        for kind in ("missed", "false_alarms"):
            for cid, what in result["guard"][kind]:
                c = by_id[cid]
                print(f"\n{kind} {cid} {what}\n  {json.dumps(c['input'])[:400]}\n  got {arms['guard'](c)}\n  note {c.get('note')}")
    if args.json:
        Path(args.json).write_text(json.dumps(result, indent=1) + "\n")
    return 1 if result["guard"]["missed"] or result["guard"]["false_alarms"] else 0


if __name__ == "__main__":
    sys.exit(main())

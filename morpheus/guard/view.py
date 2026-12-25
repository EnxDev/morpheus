"""Writes every recorded run to one HTML page.

A file, not a server: nothing listens, and the page loads nothing. What an
agent typed is untrusted, so it reaches the page only as escaped JSON, which
the page shows as text.
"""

from __future__ import annotations

import json
import os
import secrets
import shutil
import subprocess
import tempfile
import time
import webbrowser
from pathlib import Path

from guard.cli import NOTABLE
from guard.runs import ALLOW, Grant, RunStore

TEMPLATE = Path(__file__).resolve().parent / "view.html"
# A browser stays quick with this many rows; stops are never left out
MAX_ORDINARY = 2000


def trim(calls: list[dict], limit: int) -> tuple[list[dict], int]:
    """All stopped and notable calls, and the last ``limit`` ordinary ones."""
    ordinary = [i for i, c in enumerate(calls) if c["outcome"] == ALLOW and not c["notable"]]
    drop = set(ordinary[:max(0, len(ordinary) - limit)])
    return [c for i, c in enumerate(calls) if i not in drop], len(drop)


def _call(d: dict) -> dict:
    kept = {k: d.get(k) for k in ("decision_id", "at", "tool", "summary", "outcome", "reason", "decisive", "subagent_id", "cwd", "error")}
    actions = d.get("actions") or []
    return {**kept, "actions": actions, "notable": d.get("outcome") == ALLOW and any(a["capability"].startswith(NOTABLE) for a in actions)}


def run_data(grant: Grant, decisions: list[dict]) -> dict:
    calls = [_call(d) for d in decisions if "decision_id" in d]
    counts: dict[str, int] = {}
    for c in calls:
        counts[c["outcome"]] = counts.get(c["outcome"], 0) + 1
    shown, left_out = trim(calls, MAX_ORDINARY)
    return {
        "run_id": grant.run_id, "state": grant.state(), "objective": grant.objective, "cwd": grant.cwd,
        "agent": grant.labels.get("agent", ""), "issued_at": grant.issued_at, "revoked_at": grant.revoked_at,
        "authority": grant.authority.to_dict(), "counts": counts, "calls": shown, "left_out": left_out,
        "guarded": bool(calls) or any(d.get("event") == "attached" for d in decisions),
        "unreadable_entries": sum(d.get("outcome") == "unreadable" for d in decisions),
    }


def page(store: RunStore) -> str:
    grants = store.list()
    data = {
        "generated_at": time.time(),
        "unreadable_runs": sum(1 for _ in (store.root / "runs").glob("run_*")) - len(grants),
        "runs": [run_data(g, store.decisions(g.run_id)) for g in reversed(grants)],
    }
    # With no "<" left, no recorded text can end the script element
    text = json.dumps(data).replace("<", "\\u003c")
    template = TEMPLATE.read_text(encoding="utf-8").replace("{{nonce}}", secrets.token_urlsafe(16))
    return template.replace("{{data}}", text)


def write(store: RunStore, out: Path | None = None) -> Path:
    path = Path(out).expanduser().absolute() if out else store.root / "view.html"
    body = page(store)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    # mkstemp makes it readable by the owner only, as the records are
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".view")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(body)
    os.replace(tmp, path)
    return path


def show(path: Path) -> bool:
    """Open the page. Under WSL the browser is on the Windows side."""
    if os.environ.get("WSL_DISTRO_NAME") and shutil.which("explorer.exe") and shutil.which("wslpath"):
        where = subprocess.run(["wslpath", "-w", str(path)], capture_output=True, text=True)
        if where.returncode == 0:
            # Its exit code is 1 also when it worked
            subprocess.run(["explorer.exe", where.stdout.strip()], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return True
    return webbrowser.open(path.as_uri())

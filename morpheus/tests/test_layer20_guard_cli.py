"""Layer 20 — The ``morpheus`` command: launching, reporting, replaying.

The agents here are small scripts named ``claude``, ``codex`` and
``opencode``: they read the hook configuration they were started with and
call it, as the real ones do. What the real agents do with the answer is
measured in docs/evaluation/benchmark-results.md, not here.
"""

from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from tests.harness import run, section

_BIN = Path(__file__).resolve().parent.parent.parent / "bin" / "morpheus"

# Plays the calls in $PLAY through whatever hook it was given
_AGENT = '''#!{python}
import json, os, re, subprocess, sys, time
argv = sys.argv[1:]
name = os.path.basename(sys.argv[0])
hook = None
if name == "claude" and "--settings" in argv:
    hook = json.loads(argv[argv.index("--settings") + 1])["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
if name == "codex":
    for a in argv:
        m = re.match(r'hooks\\.PreToolUse=.*command=("(?:[^"\\\\]|\\\\.)*")', a)
        if m: hook = json.loads(m.group(1))
def call(event):
    p = subprocess.run(["sh", "-c", hook], input=json.dumps(event).encode(), capture_output=True)
    return "block" if p.returncode == 2 else (json.loads(p.stdout)["hookSpecificOutput"]["permissionDecision"] if p.stdout else "allow")
if os.environ.get("NO_HOOK"):
    time.sleep(float(os.environ["NO_HOOK"])); sys.exit(int(os.environ.get("CODE", "0")))
call({{"hook_event_name": "SessionStart", "session_id": "s"}})
for c in json.loads(os.environ.get("PLAY", "[]")):
    print(c, "=>", call({{"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {{"command": c}}, "cwd": os.getcwd()}}), flush=True)
time.sleep(float(os.environ.get("LINGER", "0")))
sys.exit(int(os.environ.get("CODE", "0")))
'''


class _Box:
    def __init__(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(dir=Path.home() / ".cache" if (Path.home() / ".cache").is_dir() else None)
        base = Path(os.path.realpath(self.tmp.name))
        self.repo, self.bin = base / "repo", base / "bin"
        self.repo.mkdir()
        self.bin.mkdir()
        for name in ("claude", "codex", "opencode"):
            (self.bin / name).write_text(_AGENT.format(python=sys.executable))
            (self.bin / name).chmod(0o755)
        self.env = {"PATH": f"{self.bin}:{os.environ['PATH']}", "HOME": str(base), "MORPHEUS_HOME": str(base / "state"), "MORPHEUS_PYTHON": sys.executable}

    def __enter__(self) -> _Box:
        return self

    def __exit__(self, *_) -> None:
        self.tmp.cleanup()

    def cli(self, *args: str, **env: str) -> subprocess.CompletedProcess:
        return subprocess.run([str(_BIN), *args], cwd=self.repo, env={**self.env, **env}, capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=60)

    def runs(self) -> list[dict]:
        return json.loads(self.cli("runs", "--json").stdout)


def register(run_fn=run):
    section("Layer 20 — morpheus command")

    def test_20_1():
        for agent in ("claude", "codex"):
            with _Box() as b:
                done = b.cli("run", "--ttl", "5m", "--objective", "o", "--", agent, "-p" if agent == "claude" else "exec", "x", PLAY='["git status", "git push"]', CODE="7")
                assert "git status => allow" in done.stdout and "git push => deny" in done.stdout, done
                assert done.returncode == 7, done.returncode
                assert "1 allow, 1 deny" in done.stderr and "git.push" in done.stderr, done.stderr
                (grant,) = b.runs()
                assert grant["state"] == "revoked" and grant["labels"]["agent"] == agent

    def test_20_2():
        with _Box() as b:
            done = b.cli("run", "--", "claude", "-p", "x", NO_HOOK="0")
            assert done.returncode == 3 and "NOT guarded" in done.stderr, done
            done = b.cli("run", "--", "claude", "-p", "x", NO_HOOK="0", CODE="1")
            assert done.returncode == 3, "an agent that also failed must not hide that it was unguarded"
            from guard import launch as L
            from guard.runs import RunStore, build_authority, load_profile
            store = RunStore(Path(b.env["MORPHEUS_HOME"]))
            grant = store.issue(build_authority(load_profile("unattended"), str(b.repo), 60), str(b.repo))
            keep = dict(os.environ), signal.getsignal(signal.SIGINT), signal.getsignal(signal.SIGTERM)
            os.environ.update(b.env, NO_HOOK="60")
            started = time.monotonic()
            try:
                code = L.launch(["claude", "-p", "x"], grant, store, attach_seconds=0.2)
            finally:
                os.environ.clear()
                os.environ.update(keep[0])
                signal.signal(signal.SIGINT, keep[1])
                signal.signal(signal.SIGTERM, keep[2])
            assert code == L.UNGUARDED and time.monotonic() - started < 30
            assert store.load(grant.run_id).state() == "revoked"

    def test_20_3():
        with _Box() as b:
            for argv in (["claude", "--settings", "x"], ["claude", "--bare"], ["codex", "exec", "-c", "hooks.PreToolUse=[]", "x"], ["codex", "--disable", "hooks", "exec", "x"], ["opencode", "--server", "http://x"], ["vim"], []):
                done = b.cli("run", "--", *argv)
                assert done.returncode == 2 and "morpheus:" in done.stderr, (argv, done)
            (b.repo / ".codex").mkdir()
            (b.repo / ".codex" / "hooks.json").write_text("{}")
            done = b.cli("run", "--", "codex", "exec", "x")
            assert done.returncode == 2 and "other_codex_hooks" in done.stderr, done
            assert all(g["state"] == "revoked" for g in b.runs())

    def test_20_4():
        with _Box() as b:
            p = subprocess.Popen([str(_BIN), "run", "--", "claude", "-p", "x"], cwd=b.repo, env={**b.env, "PLAY": '["ls"]', "LINGER": "60"},
                                 stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, text=True)
            assert p.stdout.readline().strip() == "ls => allow"
            p.send_signal(signal.SIGHUP)  # what a closed terminal sends
            assert p.wait(timeout=20) == 128 + signal.SIGTERM
            assert b.runs()[0]["state"] == "revoked"

    def test_20_5():
        with _Box() as b:
            issued = [json.loads(b.cli("issue", "--ttl", "5m").stdout) for _ in range(2)]
            assert b.cli("revoke", issued[0]["run_id"]).returncode == 0
            assert [g["state"] for g in b.runs()] == ["revoked", "active"]
            assert b.cli("revoke", "--all").stdout.split() == ["revoked", issued[1]["run_id"]]
            assert b.cli("revoke").returncode == 2
            assert b.cli("revoke", "run_0000000000000000").returncode == 2

    def test_20_6():
        with _Box() as b:
            assert b.cli("check", "git status").returncode == 0
            done = b.cli("check", "git status && git push origin main")
            assert done.returncode == 1 and "capability_not_delegated" in done.stdout and "origin/main" in done.stdout
            assert b.cli("check", "--allow", "git.push=origin/main", "git push origin main").returncode == 0
            assert b.cli("check", "echo > ../sibling/a").returncode == 1
            assert b.cli("check", "--folder", "../sibling", "echo > ../sibling/a").returncode == 0
            for option in ("--deny", "--allow"):
                assert b.cli("check", option, "git.psuh", "ls").returncode == 2, "a misspelt capability would protect nothing"
            assert b.cli("check", "--deny", "fs.write=/tmp", "ls").returncode == 2
            assert not b.runs()

    def test_20_7():
        with _Box() as b:
            def use(i, command, cwd=str(b.repo)):
                return {"type": "assistant", "sessionId": "a", "cwd": cwd, "message": {"content": [{"type": "tool_use", "id": i, "name": "Bash", "input": {"command": command}}]}}
            claude = b.repo.parent / "c.jsonl"
            claude.write_text("\n".join(json.dumps(x) for x in (use("1", "ls"), use("2", "touch made && git push"), use("2", "touch made && git push"))) + "\nbroken\n")
            codex = b.repo.parent / "x.jsonl"
            codex.write_text("\n".join(json.dumps(x) for x in (
                {"type": "session_meta", "payload": {"id": "b", "cwd": str(b.repo)}},
                {"type": "event_msg", "payload": {"type": "item_completed", "item": {"type": "CommandExecution", "id": "e1", "command": ["/bin/bash", "-lc", "npm install x"], "cwd": f"file://{b.repo}"}}},
                {"type": "event_msg", "payload": {"type": "item_completed", "item": {"type": "FileChange", "id": "e2", "changes": {"/etc/x": {"type": "add"}}}}},
            )))
            done = json.loads(b.cli("replay", "--json", str(claude), str(codex)).stdout)
            assert done["calls"] == 4 and done["sessions"] == 2 and done["outcomes"] == {"allow": 1, "deny": 3}, done["outcomes"]
            assert {s["capability"] for s in done["stopped"]} == {"git.push", "package.install", "fs.write"}
            assert not (b.repo / "made").exists()
            other = json.loads(b.cli("replay", "--json", "--allow", "git.push", "--against", "readonly", str(claude)).stdout)
            assert other["outcomes"] == {"allow": 2} and other["against"]["outcomes"] == {"allow": 1, "deny": 1}

    def test_20_8():
        with _Box() as b:
            b.cli("run", "--", "claude", "-p", "x", PLAY='["git status", "git push", "echo a > b"]')
            log = next(Path(b.env["MORPHEUS_HOME"]).glob("runs/*/decisions.jsonl"))
            live = [d["outcome"] for d in map(json.loads, log.read_text().splitlines()) if "outcome" in d]
            again = json.loads(b.cli("replay", "--json", str(log)).stdout)
            assert again["outcomes"] == {"allow": live.count("allow"), "deny": live.count("deny")} == {"allow": 2, "deny": 1}, again

    def test_20_9():
        with _Box() as b:
            hostile = "echo '</script><script>alert(1)</script><!--' && git push origin main"
            b.cli("run", "--objective", "totals", "--", "claude", "-p", "x", PLAY=json.dumps(["git status", hostile]))
            (Path(b.env["MORPHEUS_HOME"]) / "runs" / "run_00000000000000ff").mkdir()
            done = b.cli("view", "--no-open")
            page = Path(done.stdout.strip())
            assert done.returncode == 0 and page.parent == Path(b.env["MORPHEUS_HOME"]), done
            assert page.stat().st_mode & 0o077 == 0, "the record of a run is private"
            text = page.read_text()
            assert text.count("<script") == text.count("</script>") == 2 and "alert(1)</" not in text
            assert "default-src 'none'" in text and not re.search(r"\b(?:src|href)=|url\(|@import", text)
            data = json.loads(text.split('type="application/json">')[1].split("</script>")[0])
            assert data["unreadable_runs"] == 1
            [shown] = data["runs"]
            assert shown["objective"] == "totals" and shown["guarded"] and shown["counts"] == {"allow": 1, "deny": 1}
            stop = shown["calls"][1]
            assert stop["outcome"] == "deny" and stop["summary"] == hostile and stop["decisive"]["resource"] == "origin/main"
            other = b.repo / "page.html"
            assert b.cli("view", "--no-open", "--out", str(other)).stdout.strip() == str(other) and other.exists()

    def test_20_10():
        sys.path.insert(0, str(_BIN.parent.parent / "morpheus"))
        from guard.view import trim
        calls = [{"outcome": "deny" if i == 0 else "allow", "notable": i == 1, "n": i} for i in range(10)]
        kept, left_out = trim(calls, 3)
        assert [c["n"] for c in kept] == [0, 1, 7, 8, 9] and left_out == 5

    run_fn("20.1", "run: attaches the guard to Claude and Codex, keeps the agent's exit code, revokes the grant and reports", test_20_1)
    run_fn("20.2", "run: an agent whose hook never reports in is stopped, or the run is marked as not guarded", test_20_2)
    run_fn("20.3", "run: refuses options and other Codex hooks that would defeat the guard, and leaves no live grant", test_20_3)
    run_fn("20.4", "run: a stopped run stops the agent and revokes its grant", test_20_4)
    run_fn("20.5", "revoke: one run or all of them; no name and an unknown run are errors", test_20_5)
    run_fn("20.6", "check: judges a command without running or recording anything", test_20_6)
    run_fn("20.7", "replay: judges Claude and Codex sessions once per call, runs nothing, and compares two grants", test_20_7)
    run_fn("20.8", "replay: a run's own log gives the verdicts the run was given", test_20_8)
    run_fn("20.9", "view: writes every run to one private page that loads nothing and that a recorded command cannot break out of", test_20_9)
    run_fn("20.10", "view: a long run loses only ordinary allowed calls from the page, and says how many", test_20_10)

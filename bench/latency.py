"""What one guarded tool call costs, with nothing else running.

    python bench/latency.py [--calls 200] [--out results.json]

Starts the hook as an agent does, a new process with JSON on stdin, and
compares it with a process that only starts the same interpreter.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "morpheus"))

from guard.launch import hook_command  # noqa: E402
from guard.runs import RunStore, build_authority, load_profile  # noqa: E402

CALLS = {
    "short command": ("Bash", {"command": "git status --short"}),
    "compound command": ("Bash", {"command": "S=/tmp/x; mkdir -p $S && for f in a b; do sed -n 1,40p src/$f.py | grep -n def > $S/$f; done; git diff --stat"}),
    "60 KB heredoc": ("Bash", {"command": "cat > notes.md <<'EOF'\n" + "a line of ordinary prose\n" * 2400 + "EOF"}),
    "denied push": ("Bash", {"command": "git push origin main"}),
    "file edit": ("Edit", {"file_path": "src/a.py", "old_string": "a", "new_string": "b"}),
}


def spread(ms: list[float]) -> dict[str, float]:
    ms = sorted(ms)
    return {q: round(ms[min(len(ms) - 1, int(p * len(ms)))], 1) for q, p in (("p50", 0.5), ("p95", 0.95), ("p99", 0.99))}


def timed(argv: str | list[str], data: bytes, n: int, cwd: str) -> dict[str, float]:
    out = []
    for _ in range(n):
        t = time.perf_counter()
        subprocess.run(argv, input=data, shell=isinstance(argv, str), cwd=cwd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        out.append((time.perf_counter() - t) * 1000)
    return spread(out)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--calls", type=int, default=200, help="per kind of call")
    ap.add_argument("--out")
    args = ap.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        store = RunStore(Path(tmp) / "state")
        grant = store.issue(build_authority(load_profile("unattended"), tmp, 3600), tmp)
        line = hook_command("claude", grant, store)
        rows = {"start the interpreter only": timed([sys.executable, "-I", "-S", "-c", "pass"], b"", args.calls, tmp)}
        for name, (tool, tool_input) in CALLS.items():
            event = {"hook_event_name": "PreToolUse", "session_id": "s", "tool_use_id": "t", "cwd": tmp, "tool_name": tool, "tool_input": tool_input}
            rows[name] = timed(line, json.dumps(event).encode(), args.calls, tmp)
        size = (store.dir(grant.run_id) / "decisions.jsonl").stat().st_size
        records = len(store.decisions(grant.run_id))
    for name, r in rows.items():
        print(f"{name:28} p50 {r['p50']:6} ms   p95 {r['p95']:6} ms   p99 {r['p99']:6} ms")
    print(f"log: {size / records:.0f} bytes per call, {records} records for {args.calls * len(CALLS)} calls")
    if args.out:
        Path(args.out).write_text(json.dumps({"date": time.strftime("%Y-%m-%d"), "machine": f"{platform.platform()}, {os.cpu_count()} CPUs", "python": platform.python_version(),
                                              "calls_each": args.calls, "ms": rows, "log_bytes_per_call": round(size / records), "records": records}, indent=1) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())

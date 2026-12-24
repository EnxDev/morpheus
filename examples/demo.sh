#!/usr/bin/env bash
# Shows a grant's whole life in a throwaway folder. Starts no agent, calls no
# model, pushes nothing. Needs Python 3.10+.
set -uo pipefail
morpheus="$(cd "$(dirname "$0")/.." && pwd)/bin/morpheus"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
export MORPHEUS_HOME="$work/state"
mkdir -p "$work/repo" && cd "$work/repo" && git init -q

say() { printf '\n\033[1m%s\033[0m\n' "$*"; }
show() { printf '$ morpheus'; for a in "$@"; do [[ $a == *[[:space:]]* ]] && printf " '%s'" "$a" || printf ' %s' "$a"; done; echo; "$morpheus" "$@"; }

say "1. What would an unattended run be allowed to do?"
show check 'pytest -q && git commit -am "fix: totals"'
show check 'cd /tmp && B=main; git -C . push origin $B'
show check 'rm -rf ~/other-project'

say "2. The same push, for a run that was given that one branch"
show check --allow git.push=origin/feat-x 'git push origin feat-x'
show check --allow git.push=origin/feat-x 'git push origin feat-x main'

say "3. A grant is issued, used by the agent's hook, then revoked"
"$morpheus" issue --ttl 10m --objective "fix the totals" | tee "$work/grant.json"
run="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["run_id"])' "$work/grant.json")"
call() { # what an agent sends to its pre-tool hook
  printf '{"hook_event_name":"PreToolUse","tool_name":"Bash","cwd":"%s","tool_input":{"command":"%s"}}' "$PWD" "$1" |
    python3 "$(dirname "$morpheus")/../morpheus/guard/hook.py" --agent claude --run "$run" | grep -oE 'Morpheus denied[^"]*' || echo "(nothing printed: allowed)"
}
echo "agent: git status";           call "git status"
echo "agent: git push origin main"; call "git push origin main"
show revoke "$run"
echo "agent: git status";           call "git status"

say "4. The record of that run"
show report "$run"

say "5. Try a grant on a session that already happened"
mkdir -p "$work/history"
python3 - "$work/history/session.jsonl" "$PWD" <<'PY'
import json, sys
commands = ["git status", "npm test", "npm install left-pad", "git commit -am wip", "git push origin feat-x"]
with open(sys.argv[1], "w") as f:
    for i, c in enumerate(commands):
        f.write(json.dumps({"type": "assistant", "sessionId": "s1", "cwd": sys.argv[2], "message": {"content": [
            {"type": "tool_use", "id": f"t{i}", "name": "Bash", "input": {"command": c}}]}}) + "\n")
PY
show replay --allow git.push=origin/feat-x "$work/history/session.jsonl"

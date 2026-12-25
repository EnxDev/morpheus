# Installing and running unattended

Needs Python 3.10 or later, on Linux or macOS. No package, service or account. Tested on Linux (WSL2) only.

```bash
git clone https://github.com/EnxDev/morpheus.git ~/morpheus
ln -s ~/morpheus/bin/morpheus ~/.local/bin/morpheus
morpheus check 'git push origin main'
```

## An unattended run, with everything that helps

1. **Sandbox.** The guard decides, the sandbox enforces. Claude Code: enable `sandbox` in its settings; on Linux install `bubblewrap` and `socat` first. Codex: `--sandbox workspace-write`, but `.git` is then read-only and the run **cannot commit**; it suits runs that only edit and test. OpenCode has none: use a container.
2. **Credentials.** Give the run a token for one repository, or none. Nothing else stops a script that pushes.
3. **Guard.** `morpheus run --ttl 4h --objective "…" -- claude -p "…" --allowedTools "Bash Edit Write Read Agent"`. The last option switches off the agent's own prompts, which nobody would answer. Other agents: see the [README](../../README.md).
4. **Afterwards.** `morpheus report`, or `morpheus view` for every run on one page. Mark each stop there as right or wrong: more than one wrong stop per run means the grant, or Morpheus, does not fit your work. The marks stay in that browser. The page is a file that only you can read, and holds the commands of your runs: look before you share it.

From cron or a script, use the full path, and check for exit code 3 (not guarded).

A closed network costs something: in the benchmark, guard and sandbox together stopped 57 of 58 forbidden steps. On Claude Code they also stopped 7 of 58 permitted ones. On Codex 22 did not run: 5 that Codex refuses anyway, and most of the others because it could not commit.

## Housekeeping

Each run is a folder in `~/.local/state/morpheus/runs`, about 700 bytes a call. Nothing deletes old ones. Remove a run's folder when you no longer need it.

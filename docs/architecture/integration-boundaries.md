# Integration boundaries

```mermaid
flowchart LR
  F[Launcher: a person, script or orchestrator] -->|morpheus run --allow| M[Morpheus: what this run may do]
  M -->|hook verdict| A[Coding agent]
  A -->|permission request| O[Prompt, or an approval tool]
  O -->|answer| A
  A --> S[OS sandbox: what a process can do]
```

No arrow points into Morpheus except the launch. It calls no other tool and works with none of them installed.

| Fact | System of record | Others may |
|---|---|---|
| Grant and verdicts | Morpheus, `~/.local/state/morpheus/runs/` | Read. Only `morpheus` writes |
| Approval by a person | The agent, answered in its prompt or in a tool that listens to its permission event | Morpheus records that it asked, not the answer |
| Usage, cost, budget | The agent, or a tool that reads its usage | |
| Objective, progress, done | The launcher | Pass one line as `--objective` |

## Contracts

| From, to | Contract | Version |
|---|---|---|
| Launcher → Morpheus | `morpheus run [grant options] -- AGENT ARGS`. Exit code 3 always means that the run was not guarded. Anything else is the agent's own code, except 2 before the agent starts: a refused grant or a wrong option, with `morpheus:` on stderr | CLI, in CHANGELOG |
| Agent → Morpheus | The agent's pre-tool hook JSON on stdin | The agent's. Tested with the versions in [providers.md](../integrations/providers.md) |
| Morpheus → agent | Nothing, or `permissionDecision` `ask` or `deny` with a reason. Exit 2 is a block | Same |
| Morpheus → readers | `decisions.jsonl`, `grant.json`, `morpheus runs --json`, `morpheus report --json` | `"v": 1` in every line. A field may be added; removing or renaming one raises it |

## When something fails

| Failure | Result |
|---|---|
| Grant missing, unreadable, expired or revoked | Every call denied |
| Hook crashes, is missing, or takes over 10 s | Call denied |
| Agent does not run the hook at all | Unattended run stopped within 45 s, exit 3. It was unguarded until then |
| Decision cannot be written to the log | Call denied |
| An approval tool is down | The agent shows its own prompt. Nothing is approved |

## Using it from an orchestrator

Whatever starts unattended runs decides the objective, the branch and the time limit, and passes them as a grant:

```bash
morpheus run --ttl 4h --objective "fix the totals" --allow git.push=origin/feat-x -- \
  claude -p "…" --allowedTools "Bash Edit Write Read Agent"
```

It checks for exit code 3, and reads what was refused from `morpheus report --json`. Counting retries, turns and spending stays its own job.

An approval tool needs no integration by design: with `--profile supervised` in an attended Claude Code session the hook answers `ask`, and the agent raises its normal permission request. This was not tested with any such tool.

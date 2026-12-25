# Architecture

`morpheus run` starts one agent under one grant. The agent asks the grant before every tool call, through its own hook. There is no server.

```mermaid
flowchart TB
  O[Owner or launcher] -->|morpheus run| L[launch.py]
  L -->|issues| G[(grant.json)]
  L -->|starts, hook attached to this process only| A[Claude Code, Codex or OpenCode]
  A -->|each tool call| H[hook.py]
  H --> K[actions.py and shell.py: what would this call do?]
  K --> R[runs.py and task_authority.py: does the grant cover it?]
  G --> R
  R -->|append| J[(decisions.jsonl)]
  R -->|nothing, ask or deny| A
  A --> B[Agent's own rules and OS sandbox]
  B --> M[This machine]
  J --> T[report and view]
  S[(Past sessions)] --> Y[replay.py] --> K
```

| File in `morpheus/guard/` | Job |
|---|---|
| `shell.py` | Reads a command line into words, as the shell would |
| `actions.py` | Turns one tool call into named actions with resources. The specification is [capabilities.md](../operations/capabilities.md) |
| `runs.py` | Profiles, grants, storage, the decision, redaction |
| `hook.py` | One process per call. Every failure is a block |
| `launch.py` | Attaches the hook, checks that it reported in, revokes at the end |
| `replay.py` | Judges past sessions with the same code. Runs nothing |
| `view.py`, `view.html` | Writes all runs to one page that loads nothing. No server |
| `opencode/` | The plugin OpenCode needs, because its hooks run in its own process |

`morpheus/policies/task_authority.py` holds the decision order and is shared with the MCP proxy.

**Rules a change must keep**

- The guard can only tighten. When it allows, it prints nothing, and the agent's own rules still decide.
- No model takes part. The same call and grant give the same verdict.
- What cannot be read is `shell.opaque`, and an unattended run does not get that.
- Standard library only, so it works before anything is installed.

## Audit and telemetry

```mermaid
flowchart LR
  H[hook.py] -->|one line per call, before the call runs| J[(runs/ID/decisions.jsonl)]
  J --> R[morpheus report]
  J -.->|not built: map when the convention is merged| T[OpenTelemetry]
  A[Agent] -->|its own usage and transcripts| O[Usage and cost tools]
  A -->|its own OTel events, if enabled| V[Any viewer]
```

A line holds the run, agent, session, subagent, call id, tool, model where the agent states it, a shortened input with secrets masked, the actions, verdict, reason, a digest of the grant, and the time taken. It holds no reasoning, no prompt and no output of a tool. "Allowed" does not mean "ran": the agent's own rules may still refuse.

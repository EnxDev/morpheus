# Configuration

There is no configuration file. A run is a profile plus options.

| Profile | For | In short |
|---|---|---|
| `unattended` (default) | Nobody is watching | Work in the folder and `/tmp`, commit. No push, install, publish, deploy, sign-in, secrets, MCP tools. May also write to Claude's own `~/.claude/plans` and `~/.claude/projects` (plans and memory), which other sessions share |
| `supervised` | You are there | The same, but asks for those, and allows MCP tools and the agent's other tools. Only an attended Claude Code session can ask: elsewhere they are denied |
| `readonly` | Review, research | Writes only in the temporary folder |

| Option | Meaning |
|---|---|
| `--allow CAP[=RESOURCE]` | Adds one permission to this run: `--allow git.push=origin/feat-x` |
| `--deny CAP` | Removes one. Wins over every `--allow` |
| `--folder DIR` | The run may change files there as well |
| `--ttl 30m` | Lifetime. Default 4 h |
| `--objective "…"` | Kept in the record |

Capabilities are listed in [capabilities.md](capabilities.md). An unknown name is an error, so a typing mistake cannot pass unseen.

## Your own profile

[`examples/profile.json`](../../examples/profile.json) is a run that may install packages and push branches under `agent/`, but not commit elsewhere:

```bash
morpheus check --profile examples/profile.json 'git push origin agent/totals'
```

Lists are `allowed`, `requires_confirmation` and `denied`. `scopes` limits a capability to resources, with `*` as a wildcard and `{cwd}`, `{tmp}`, `{home}` filled in for each run. A profile is read only when you name it, never because it lies in the project.

## Choosing a grant

Try it on what already happened before you rely on it:

```bash
morpheus replay ~/.claude/projects                       # what would the default stop?
morpheus replay --allow package.install ~/.claude/projects
morpheus replay --against supervised ~/.claude/projects  # two profiles side by side
```

This shows verdicts on old calls. It does not show what the agent would have done after a refusal, nor incidents prevented.

## Variables

| Name | Meaning |
|---|---|
| `MORPHEUS_HOME` | Where grants and records live. Default `$XDG_STATE_HOME/morpheus`, else `~/.local/state/morpheus` |
| `MORPHEUS_PYTHON` | Interpreter for `bin/morpheus` |

The proxy has its own: [docs/proxy/configuration.md](../proxy/configuration.md).

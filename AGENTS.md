# AGENTS.md

Architecture for whoever changes this code. Conventions are in [CLAUDE.md](CLAUDE.md).

## What Morpheus is

A written, expiring permission for one run of a coding agent.

> What the agent can do = what its user may do ∩ what this run was given

It never replaces the application's own authorization, and it can only tighten what the agent's own rules allow. The threat is an agent that is over-eager or misled, not a program that wants to escape: [trust boundaries](docs/architecture/trust-boundaries.md).

## The parts

| Part | State |
|---|---|
| `morpheus/guard/`, `bin/morpheus` | The product: [target architecture](docs/architecture/target-architecture.md). Standard library only |
| `morpheus/policies/task_authority.py` | The grant and its decision order. Shared by guard and proxy |
| `morpheus/proxy/`, `controls.py`, `audit/`, `llm/` | MCP proxy. **Frozen**: fixes, no features. [How it works](docs/proxy/mcp-proxy.md) |
| `morpheus/tests/`, `bench/` | Tests; labelled commands and benchmark with real agents |

## Rules that hold the guard together

- **Allow prints nothing.** An explicit allow would override the agent's own rules and sandbox prompts.
- **Every failure denies.** Agents run a call whose hook crashed. So the hook exits 2 for everything unexpected, and the launcher stops an agent that never ran it.
- **No `ask` where nobody can answer.** Codex runs the call on `ask`. Only an attended Claude Code session gets it.
- **Nothing from the project folder widens a grant.** The agent can write there.
- **`tool.*` is not for unattended profiles.** A tool that appears in a later version is denied until someone names it.
- **The shell reader is frozen.** It changes for a mistake seen in use, with the command added to `bench/review-cases.json` first. What it cannot read stays `shell.opaque`.
- **The record comes first.** If it cannot be written, the call is denied. No reasoning, prompts or tool output go in it.
- **Replay uses the same code as the live hook,** and reports changed verdicts, never incidents prevented.

## In the proxy

Level 0 is the grant, and it is the boundary. Levels 1 (risk by tool name) and 2 (optional check by a model) are heuristics an operator may switch off. Levels 1 and 2 do not run on `/mcp/` when a run grant is in force. Grants live in the proxy's memory: a restart drops them. No grant endpoint may ever become an MCP tool, because that is the surface the agent speaks to (test 17.11).

## Do not add

A gateway, a policy language, an approval interface, spending limits, a rule that a model decides, or support for an agent nobody here uses. Each was weighed and left out: [recommendation](docs/strategy/final-recommendation.md).

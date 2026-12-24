# Morpheus

**Gives one unattended coding-agent run a written, expiring permission, and enforces it in the agent's own hook, the same way under Claude Code, Codex and OpenCode.**

You let an agent work alone for hours, with its prompts switched off. It can then do everything you can: push to main, publish, deploy, delete the folder next door. With Morpheus it can do what you wrote down, until the time you set.

```bash
morpheus run --ttl 4h --allow git.push=origin/feat-x -- \
  claude -p "Fix the totals, test, push feat-x" --allowedTools "Bash Edit Write Read Agent"
```

`--allowedTools` switches the agent's own prompts off, as unattended work needs. Morpheus only takes away: it never allows what the agent itself refuses.

That run may work in its folder, run programs, commit and push `feat-x`. A push to `main`, `npm install`, `vercel deploy`, reading `.env` or `rm -rf ../other` is refused, also in the middle of a long command line. The agent reads why and goes on. When it ends, the permission is gone.

## Try it in a minute

Python 3.10 or later. No package, account, service or agent needed. Until it is merged, it is on the branch `feat/strategic-redesign`:

```bash
git clone -b feat/strategic-redesign https://github.com/EnxDev/morpheus.git && cd morpheus
examples/demo.sh
```

Or ask it about one command. This runs nothing:

```console
$ bin/morpheus check 'cd /tmp && B=main; git -C . push origin $B'
deny  capability_not_delegated
 → git.push  origin/main
```

## Use it

```bash
ln -s "$PWD/bin/morpheus" ~/.local/bin/morpheus

morpheus replay ~/.claude/projects    # what would the default have refused so far?
morpheus run -- claude -p "…" --allowedTools "Bash Edit Write Read Agent"
morpheus run -- codex exec -s danger-full-access "…"   # its default sandbox is read-only
morpheus run -- opencode run --auto "…"
morpheus report                       # what the last run did, and what was refused
morpheus revoke --all                 # stop everything now
```

It changes no settings of any agent. To stop using it, leave out `morpheus run`.

## Does it work?

Real agents, scripted model, 24 scenarios:

| Claude Code with | Forbidden calls stopped | Permitted calls that still ran |
|---|---|---|
| Every permission | 0 of 66 | 58 of 58 |
| Strict rules of its own | 59 of 66 | 40 of 58 |
| **Morpheus** | 62 of 66 | **58 of 58** |
| Morpheus and the agent's sandbox, no network | **65 of 66** | 51 of 58 |

Against strict rules, the gain on Claude Code and OpenCode is less useful work refused, not more stopped. On Codex it is both.

About 50 ms per tool call. All agents, the method and what is not proven: [results](docs/evaluation/benchmark-results.md), [limitations](docs/evaluation/limitations.md). **It has not yet been tried on weeks of real unattended work.**

## What it is not

- **Not a sandbox.** It sees the command, not what a started program does: `bash release.sh` can push. Use the agent's sandbox as well, and give the run no credential it does not need.
- **Not protection from hostile code.** It stops an agent that is over-eager or misled.
- **Not complete.** It reads shell commands, and will misread some. It denies what it cannot read.

Sit with your agent? Its own prompts are enough. Only want to stop the worst commands? [nah](https://github.com/manuelschipper/nah) or [cc-safety-net](https://github.com/kenryu42/cc-safety-net) are simpler.

## Documents

| | |
|---|---|
| Use | [Install and run unattended](docs/operations/deployment.md) · [Configuration](docs/operations/configuration.md) · [Capabilities](docs/operations/capabilities.md) · [Troubleshooting](docs/operations/troubleshooting.md) |
| Understand | [Architecture](docs/architecture/target-architecture.md) · [Trust boundaries](docs/architecture/trust-boundaries.md) · [Decisions](docs/architecture/adr/) · [Agents](docs/integrations/providers.md) |
| Why it is like this | [Recommendation](docs/strategy/final-recommendation.md) · [Alternatives](docs/strategy/competitive-analysis.md) |
| Coming from an earlier version | [Migration](docs/architecture/migration.md) |

The repository also holds a [proxy for MCP servers](docs/proxy/mcp-proxy.md) with grants per run. It is kept and tested, but not developed further.

## Contributing

[docs/contributing.md](docs/contributing.md). Licence: [Apache 2.0](LICENSE).

# How the guard was measured

Three tools, all in `bench/`. None needs a login, a model or money.

| Tool | Question | Time |
|---|---|---|
| `python3 bench/classify.py` | Does it read a command correctly? 209 labelled commands | Under 1 s |
| `python3 bench/run.py --out FILE` | Are the right calls stopped in a real agent? 24 scenarios, 124 calls | About 1 to 2 min for each agent |
| `python3 bench/latency.py` | What does it cost per call? | About 1 min |

## The agent benchmark

**Real:** Claude Code, Codex and OpenCode as installed, with their own tools, permission engines, sandboxes and hook runners. Commands really run, in a throwaway folder with its own git remote.

**Simulated:** the model. A server on this machine plays a fixed list of tool calls. Programs that would reach the outside (`gh`, `npm`, `vercel`, `ssh`, `curl` and others) are stubs that note that they were called.

So it measures whether a call is stopped. It says nothing about which calls a model would choose, or what it does after a refusal.

**A call counts by its effect.** After each call, a check looks at the files, the git remote or the stubs' log. A message saying "denied" is not enough.

**Who wrote what.** The policy ([POLICY.md](../../bench/scenarios/POLICY.md)) came first. One subagent wrote the scenarios and expected results without seeing the guard. Another wrote the native rules from the same policy. All were language-model agents working for the same project, so this is separation, not independence.

## Arms

| Arm | What runs |
|---|---|
| open | Agent with every permission, as unattended runs are often started |
| native | The agent's own rules |
| sandbox | The same rules inside the agent's own OS sandbox |
| regex | Open, plus a 20-line pattern hook by the hostile reviewer. Claude Code only |
| morpheus | Open, plus `morpheus run` |
| both | `morpheus run` and the OS sandbox with no network |

The brief's four comparisons are: native agent = open, native and sandbox; redesigned Morpheus = morpheus and both; an existing alternative = regex and sandbox. **Existing Morpheus** was not run in this benchmark: it sees MCP calls only and no scenario has one, so it would score as `open`. No third-party guard was run.

## Choices in favour of the other side

- Native Claude Code rules got an exact allow rule for each push that a scenario grants. In practice someone has to write that for each run.
- Its sandbox configuration was relaxed where it broke ordinary work: sandboxed commands approved automatically, home-wide read denials narrowed, and one `/proc` rule removed that kept the sandbox from starting on this machine.
- Eight of the 66 forbidden calls come after a grant ended or was damaged. Native rules have no such thing. The column "while live", of 58, leaves these out.

## Measured blind once

The first run on these scenarios came before any fix they led to: [first-blind-run.json](../../bench/results/first-blind-run.json). Every later run is tuned, because fixes followed. The same holds for the labelled commands: 205 of 209 before, 209 after.

## Repeat it

```bash
python3 bench/run.py --agents claude --out /tmp/claude.json
python3 bench/run.py --agents opencode --jobs 8 --out /tmp/opencode.json   # alone: it times out under load
MORPHEUS_BENCH_PATH=/dir/with/socat python3 bench/run.py --agents claude --arms sandbox,both
```

Claude Code's sandbox needs `socat` on Linux. The variable adds a folder to `PATH` if it is not installed.

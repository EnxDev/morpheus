# Agents and models

| | Claude Code | Codex | OpenCode |
|---|---|---|---|
| Tested version | 2.1.358 | 0.180.0 | 2.6.6 |
| How the guard attaches | `--settings` with a `PreToolUse` hook | `-c` options with a `PreToolUse` hook | Plugin, through `OPENCODE_CONFIG_CONTENT` |
| `ask` | Yes, when attended | Denied instead | Denied instead |
| Subagents | Judged, with their id | Judged | Judged |
| Refused at launch | `--settings`, `--bare`, `--safe-mode` | `-C`, options that change hooks or features, and any run where other hooks are configured | `--server`, and an `OPENCODE_CONFIG_CONTENT` that is not JSON |
| OS sandbox of its own | Yes; on Linux it needs `bubblewrap` and `socat` | Yes | **None** |
| Run with a real model | Yes, twice: fix, test, commit, refused push | Yes, once: the same | With the scripted model only |

**Local models** (Ollama and others) need nothing here. The guard sees tool calls, not models, so any model that one of these agents can use is covered. We did not run one.

**Another agent** can be added if it has a hook that runs before every tool call and can block. Gemini CLI, Copilot CLI and Grok Build have one according to their documents. None is supported.

If an agent update changes its hook, the calls are denied or the launcher stops the run. `python3 bench/run.py --agents claude --arms open,morpheus` checks a new version without a login.

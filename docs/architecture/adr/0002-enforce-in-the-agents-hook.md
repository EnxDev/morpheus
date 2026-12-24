# 2. Enforce in the agent's own hook

Accepted, 2026-12-24.

**Problem.** The check has to sit where every tool call passes.

**Alternatives.** An MCP gateway sees MCP only. Replacing the shell with a wrapper misses file tools. A sandbox sees system calls, not "push to origin/main". Writing each agent's native rules gives no expiry, and each vendor's rules mean something else.

**Solution.** The pre-tool hook of Claude Code and Codex, and a small plugin for OpenCode. One Python process per call.

**Evidence.** About 50 ms per call, of which some 6 ms is the interpreter alone ([results](../../evaluation/benchmark-results.md)). Real agents of all three kinds were stopped with the same reason code.

**Trade-offs.** The hook sees the command, not what it does. It depends on three vendors' contracts, which change.

**Impact.** `morpheus/guard/hook.py`, `launch.py`, `opencode/`.

**Migration.** None: opt-in for each run.

**Rollback.** Start the agent without `morpheus run`.

# 3. Attach to one process, and fail closed

Accepted, 2026-12-24.

**Problem.** A hook in global settings affects every session and must be uninstalled. And all three agents can lose a hook silently: a crash, a timeout, or a hook Codex does not trust means that the call runs.

**Alternatives.** Install into settings: stays behind, and affects attended work. Trust the agent's own `onFailure` alone: does not cover a hook that never starts.

**Solution.** Pass the hook on the command line of this one process. Turn every failure into exit 2. Make the hook report at session start, and stop an unattended agent that has not reported within 45 s. Revoke the grant when the process ends.

**Evidence.** An OpenCode run started without its plugin was stopped with exit 3. A deleted hook file blocked the call. Codex skipped an untrusted hook without a message.

**Trade-offs.** An agent started in another way is not guarded. An unguarded run can act for up to 45 s. For Codex the launcher must pass a flag that trusts hooks, so it refuses if other hooks are configured there.

**Impact.** `launch.py`.

**Migration.** None.

**Rollback.** None needed: nothing persists.

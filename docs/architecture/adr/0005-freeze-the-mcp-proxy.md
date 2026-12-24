# 5. Freeze the MCP proxy

Accepted, 2026-12-24. The owner may still decide to remove it.

**Problem.** The proxy works and is tested, but does not see the shell and file tools, through which coding agents do almost everything.

**Alternatives.** Remove it, as the hostile reviewer advised. Develop it into a gateway, against established open-source ones.

**Solution.** Keep the code and tests. Fix defects. Add nothing.

**Evidence.** It shares only `task_authority.py` with the guard, which does not import it. An agent with MCP tools only, and no shell, has no hook that the guard could use.

**Trade-offs.** Its dependencies still need security updates, and a reader sees two ways in.

**Impact.** Documents under `docs/proxy/`.

**Migration.** None.

**Rollback.** Delete `proxy/`, `controls.py`, `audit/` and `llm/` with layers 08 to 11c, 17 and 18, and the parts of layer 16 that import the proxy. The guard does not notice.

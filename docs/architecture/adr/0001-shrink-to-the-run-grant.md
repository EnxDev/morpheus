# 1. Shrink Morpheus to the grant for one run

Accepted, 2026-12-24.

**Problem.** Morpheus had four products in one repository. None saw the calls that coding agents make.

**Alternatives.** Nine, scored in the [decision matrix](../../strategy/decision-matrix.md). Closest: sandbox only (5.85 against 6.10), retire (4.55).

**Solution.** One thing: a written, expiring permission for one unattended run, enforced, recorded and testable on past sessions.

**Evidence.** Coding agents act almost only through the shell and file tools, not MCP. No project found has the grant on all three agents. In the benchmark the guard stopped 62 of 66 forbidden steps and none of the 58 permitted ones on Claude Code and OpenCode.

**Trade-offs.** A narrow tool, easy to copy, with few possible users.

**Impact.** The README, the documents and most of the code.

**Migration.** [migration.md](../migration.md).

**Rollback.** Commit `06dd8f7`. The trial in the [recommendation](../../strategy/final-recommendation.md) says when to retire this as well.

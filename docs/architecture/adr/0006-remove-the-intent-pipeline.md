# 6. Remove the intent pipeline

Accepted, 2026-12-24.

**Problem.** Parser, clarifier, decision engine, IBAC, plan review, executor, SDK and two web interfaces were most of the repository. No known user, and no link to the grant.

**Alternatives.** Leave it, marked as old: it still has to be built, updated and explained. Move it to its own repository: work for no one.

**Solution.** Delete it in one commit.

**Evidence.** Nothing that stays imports it. Agents make their own plans. Two of its tests failed and ten were skipped before the work began.

**Trade-offs.** Anyone who used the SDK from the public repository is cut off. None is known.

**Impact.** 19,267 lines, lock files included.

**Migration.** [migration.md](../migration.md).

**Rollback.** Revert the commit, or use commit `06dd8f7`.

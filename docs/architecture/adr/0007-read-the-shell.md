# 7. Read the command line instead of matching patterns

Accepted, 2026-12-24.

**Problem.** Agents write compound lines (`cd x && a | b; c`). A push is rarely at the start of one.

**Alternatives.** Patterns: twenty lines, measured below. A parser library such as tree-sitter-bash: a compiled dependency for a tool that must start anywhere. A model: slow, and not repeatable.

**Solution.** A small reader in Python that follows quoting, substitution, loops, wrappers, `cd` and literal variables, and calls the rest `shell.opaque`.

**Evidence.** Compared with tree-sitter-bash on a large private set of real commands, it missed none of the commands that parser found. That set is not published, so this cannot be repeated. In the benchmark a pattern hook stopped 24 of 66 forbidden steps, the guard 62.

**Trade-offs.** It is most of the code, and it is never complete. After three reviews it is frozen ([trust boundaries](../trust-boundaries.md)).

**Impact.** `shell.py`, `actions.py`.

**Migration.** None.

**Rollback.** A profile without `shell.run` denies every shell command.

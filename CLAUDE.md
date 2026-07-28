# CLAUDE.md

Conventions for writing code in this repo. Architecture and system
design live in [AGENTS.md](AGENTS.md) — read it before changing how a
control layer behaves.

## Comments

- Explain **why**, not what. Never restate the code in prose.
- One line where one line does. Don't write a paragraph for an
  `if` statement.
- Say a thing once. Put a non-obvious invariant in the docstring, not
  repeated at every call site.
- Long comments are earned, not default. Reserve them for security
  fail-closed paths, threading contracts, and decisions a reader would
  otherwise undo by accident — and keep them to the reasoning, not the
  narration.
- Don't write changelogs in comments. "Pre-swap this did X, post-swap
  it does Y" belongs in CHANGELOG.md or git history.
- Module docstrings: what the module is for and any invariant a caller
  must not break. Not a product pitch.
- `── section ──` banners are the house style in long modules. Keep them.

## Python

- Develop on 3.11 (`morpheus/.venv`). The supported floor is **3.10+**,
  so don't reach for 3.11-only features (`typing.Self`, `except*`,
  `tomllib`, `enum.StrEnum`) without raising the floor deliberately.
- `from __future__ import annotations` at the top of every module;
  modern unions (`X | None`), never `Optional[X]`.
- Dataclasses for structured data. Anything that reaches the audit trail
  gets a `to_dict()`.
- Imports are flat, relative to `morpheus/`: `from proxy.discovery
  import ToolDiscovery`, not `from morpheus.proxy.discovery import ...`.
  Entry points do the `sys.path.insert` themselves. The
  `morpheus/__init__.py` shim exists for external consumers — don't
  route internal imports through it.

## Tests

- No pytest. Custom harness in `tests/harness.py`.
- One file per layer: `tests/test_layerNN_name.py`, exporting
  `register(run_fn=run)`. Register it in `tests/run_all_tests.py` or it
  does not run.
- Test IDs are `NN.M` strings and the descriptions are the docs — write
  them as behavior statements, not labels.
- Run: `cd morpheus && .venv/bin/python tests/run_all_tests.py`
- Write the test first and watch it fail. A test that has never failed
  proves nothing.
- No timing races in tests. Don't poll a flag from a watcher thread and
  hope it lands between two async requests — target the specific request
  you mean to affect. Interpreter speed changes the interleaving, and a
  test that passes only on one Python version is testing the scheduler.

## Security invariants

These are not style. Breaking one is a bug regardless of test status.

- **Fail closed.** Every authority path defaults to deny. "No rule
  matched" is not permission. This repo has shipped that bug twice
  already — see the `_UNKNOWN_ACTION` sentinel in `policies/ibac.py`.
- **The LLM proposes, deterministic code decides.** The model may return
  a score or a proposal; a threshold in Python decides. The LLM is used
  in exactly three places (parser, clarifier, coherence check) — adding
  a fourth is an architecture change, not an implementation detail.
- **Never infer authority from naming conventions.** `read_*` describes
  how an operation looks, not what was delegated.
- **Every decision is explainable.** Emit a stable machine-readable
  reason code, and get it into the audit trail.
- **Document only what ships.** If a control is implemented but not
  wired into any entry point, say so where you describe it. Docs in this
  repo have claimed enforcement that did not exist — don't add a third
  instance.

## Commits

[Conventional Commits](https://www.conventionalcommits.org/). Older
history uses a legacy `[bracket-prefix]` style — don't copy it.

```
type(scope): imperative summary, lowercase, no trailing period

Body: why this change, and what it replaces. Wrap at 72.

Refs #123
```

**Types** — the set this repo uses:

| Type | For |
|---|---|
| `feat` | new behavior a caller can observe |
| `fix` | a defect in shipped behavior |
| `refactor` | restructuring with no behavior change |
| `test` | tests only |
| `docs` | documentation only |
| `chore` | build, deps, tooling, dead-code removal |

Security fixes are `fix` — record the security framing in CHANGELOG.md's
`### Security` section, not as a custom commit type. A non-standard type
breaks commitlint and semantic-release.

**Scope** is the subsystem, matching the source tree: `execution`,
`decide`, `audit`, `proxy`, `ibac`, `task-authority`, `parser`. For
test-only commits use the layer: `test(layer16): …`. Omit the scope when
a change is genuinely repo-wide.

**Breaking changes** get `!` before the colon *and* a footer:

```
feat(upstream)!: stop exposing set_validated_intent as an MCP tool

BREAKING CHANGE: deployments that set intent over MCP must use
POST /proxy/intent, or pass --allow-mcp-intent-write to restore
the previous behavior.
```

**Rules:**

- Summary ≤ 72 chars, imperative mood ("add", not "added"/"adds").
- One logical change per commit. If the body needs "and also", split it.
- The body is where this repo puts its value — state the previous
  behavior and the new one when you change a decision path, and say why.
  See `58cf605` for the house style.
- Never mention the tool that wrote the code. Describe the change.
- A commit that changes public API or security behavior updates
  CHANGELOG.md in the same commit.

## Scope

- Don't fix unrelated things in passing. Flag them instead.
- Update CHANGELOG.md when public API or security behavior changes.

# What Morpheus was on 2026-12-24

Labels used in all strategy documents: **[M]** measured here, **[V]** verified in a primary source, **[C]** claim by the vendor or author, **[O]** our opinion, **[A]** assumption, **[U]** unverified.

## What it contained

| Part | What it did | State |
|---|---|---|
| Intent pipeline (parser, validator, clarifier, decision engine, IBAC, plan review, executor, SDK, API) | Turned a sentence into a validated plan, then ran it | Worked in tests. No user outside its own demos [A] |
| MCP proxy | Checked each MCP call against a task grant, risk rules and an optional LLM coherence check | Worked. Per-run grants with expiry and revocation |
| React tester, HR chatbot demo | Showed the pipeline | Built. Static |
| Tests | 351 in 18 layers: 339 passed, 2 failed (a dead OpenAI key), 10 skipped (needed a running backend) [M] | |

Repository: public, Apache-2.0, 0 stars, 0 forks, 0 issues [V].

## The finding that decided the rest

Morpheus's aim was that an agent should hold only the authority of its task. It enforced that on MCP. But coding agents act almost only through the shell and file tools, usually in compound lines such as `cd x && a | b; c`. We saw this in one developer's own sessions. They are private, so no figures are given here.

So the old Morpheus could not see the calls that matter, and a rule that matches the start of a command line would have missed almost every push.

## Technical problems found

- A string where a grant expected a list became the wildcard `*`: a grant that allowed everything. Fixed, with a test that failed first.
- The stdio bridge had no grant check at all. Its documents said so.
- 194 ruff and 30 mypy findings. Neither tool was configured, so nobody had been told [M].

## What was worth keeping

- `TaskAuthority`: deny by default, stable reason codes, expiry, one small file.
- The idea of a grant for one run, issued by a trusted launcher and never by the agent.
- The rule that a model may propose but deterministic code decides.

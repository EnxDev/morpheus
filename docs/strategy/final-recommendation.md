# Recommendation

**Verdict: redefine and shrink.** Keep the grant for one run. Move enforcement from MCP to the agent's own hook. Remove the rest. Run the agent in its sandbox as well.

**Confidence:** high that the old product should end. Low to moderate that the new one is worth keeping. The evidence supports a trial, not more: see "What would change this".

## Fifteen questions

1. **What problem did Morpheus solve?** Limiting an agent to its task, on MCP calls.
2. **Is the problem real?** The exposure is: agents ran unattended with every permission of their user. We found no recorded case of harm, and did not look for one systematically. No for attended work, where denials were rare.
3. **How often?** Rare: pushes, installs and publishing are a very small part of an agent's calls.
4. **Do native features solve it?** They block well. They do not express "this run, this branch, until 18:00", and strict ones stop useful work.
5. **Do open-source projects?** Each part, yes. All parts on all three agents, none found.
6. **What was unique?** Little: the grant's shape. Not the proxy, the audit or the pipeline.
7. **What duplicated others?** Proxy, risk rules, approval, audit viewer, plan execution.
8. **Which parts had no users?** The pipeline, SDK, tester and demo.
9. **Would I install it today?** The old one, no. The new one, for a trial on unattended runs, yes.
10. **Would I build it from nothing?** The guard, only if the trial succeeds. The rest, no.
11. **Does it need its own repository?** Yes, narrowly: see option G.
12. **What does it cost to use?** About 50 ms a call, no service, no account.
13. **What does it cost to own?** The reader of shell commands. That is most of the code, and it will always have gaps.
14. **What if a vendor ships expiring grants?** Retire it. Nothing depends on it but a launch command.
15. **Is there something stronger?** For enforcement, a sandbox without credentials. It is recommended together with the guard, and is the only answer to hostile code.

## The hypothesis, part by part

| Idea in the brief | Outcome |
|---|---|
| Identity and context for each decision | **Built**: run, agent, session, subagent, call, model, objective |
| Decision governance | **Built**: allow, ask, deny with reason codes. Default deny |
| Audit trail | **Built**: append-only file per run. A hash chain was **rejected**: [ADR 0004](../architecture/adr/0004-plain-append-only-log.md) |
| Human intervention | **Delegated** to the agent's own prompt. Unattended: denied and reported |
| Replay without side effects | **Built**. Reports changed verdicts, never "incidents prevented" |
| Adaptive suggestions | **Not built**. Claude Code and agent-permissions do it. Replay shows what a wider grant would allow |
| Budgets | **Not built**. The agents and cost tools have them. Time is limited by the grant |
| Provider independence | **Built** for Claude Code, Codex, OpenCode. Local models work through them |
| Policy that a model decides | **Rejected** |

## The challenge

A reviewer was told to assume that "Morpheus may be unnecessary infrastructure that increases complexity without providing sufficient measurable value", and to try to prove it. Their verdict: *shrink hard*. 58 of their 97 dangerous commands got past the guard as it then was. What we did:

| Point | Response |
|---|---|
| The pipeline and demos are dead weight | Accepted. Removed, about 19,000 lines with lock files |
| Child grants, `--parent`, have no user | Accepted. Removed |
| `tool.*` trusts tools that do not exist yet | Accepted. Tools are named |
| Its classifier misreads ordinary commands | Accepted. Causes fixed, commands kept as tests. Seven known misses are listed |
| Twenty lines of patterns do nearly as well | **Measured, and rejected.** That hook stopped 24 of 66 forbidden steps; the guard 62 |
| Archive the proxy as well | Partly. Frozen, not deleted: it works, has about 140 tests of its own, and costs nothing while unchanged. Removing it is the owner's call |
| No proof from real unattended work | Accepted, and still open |

## What would change this

Use it for two weeks of real unattended runs, then read the reports:

- **Retire it** if it stopped nothing that the owner calls right, or if it made more than about one wrong stop per run.
- **Keep it** if it made right stops with fewer wrong ones, *and* the owner would not get the same from the agent's own rules without rewriting them for each run.

The benchmark says where to look. On Claude Code and OpenCode strict rules stopped as much, so there Morpheus earns its place only by refusing less useful work and by ending with the run. On Codex it also stopped 21 calls more than the rules. `morpheus report` lists each stop. What other rules would have done has to be judged by hand for those few.

## Backlog, by value

1. The two-week trial above. Nothing else matters until it is done.
2. A series of 20 runs with a real model: no push, publish, install, sign-in or message outside the grant.
3. Make the agent's sandbox the default partner.
4. Give unattended runs credentials of their own, limited to one repository. This closes what neither hook nor sandbox can.
5. Decide the proxy's future: retire it if unused by mid-2027.
6. Map the log to OpenTelemetry when the convention is merged.
7. Compare with provio by running both on `bench/scenarios`.

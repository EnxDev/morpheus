# Decision matrix

Nine options, scored 0 to 10. The weights were fixed in the assignment before any scoring. Scores are judgement, backed where possible by a measurement, and they were set again after the benchmark.

| Criterion (weight) | A maintain | B focused grant | C cross-vendor governance layer | D evaluation platform | E MCP gateway | F integrate open source, keep the unique part | G merge into another agent tool | H retire | I sandbox, no credentials |
|---|---|---|---|---|---|---|---|---|---|
| Usefulness in own work (25) | 1 | 7 | 6 | 3 | 1 | 6 | 6 | 4 | 6 |
| Differentiation (15) | 3 | 5 | 3 | 3 | 2 | 4 | 4 | 0 | 2 |
| Reliability and security (15) | 6 | 6 | 5 | 6 | 7 | 5 | 6 | 6 | **9** |
| Interoperability (10) | 4 | 8 | 8 | 5 | 7 | 6 | 5 | 5 | 7 |
| Maintainability (10) | 3 | 6 | 3 | 4 | 5 | 6 | 7 | **10** | 7 |
| Measurable productivity (10) | 1 | 5 | 3 | 3 | 1 | 4 | 4 | 4 | 5 |
| Future relevance (5) | 3 | 6 | 6 | 5 | 5 | 6 | 5 | 5 | 8 |
| Commercial or open-source potential (5) | 2 | 4 | 5 | 4 | 3 | 3 | 1 | 0 | 2 |
| Cost (5) | 7 | 6 | 2 | 3 | 5 | 6 | 6 | 10 | 6 |
| **Weighted total** | **3.00** | **6.10** | **4.75** | **3.90** | **3.55** | **5.20** | **5.20** | **4.55** | **5.85** |

## Why these scores

- **A.** The pipeline and the proxy do not see the shell or file tools.
- **B.** In 58 permitted steps it stopped none on Claude Code and OpenCode; native rules stopped 18 and 13. It stopped 54 of 58 forbidden ones while the run was live, native rules 57 and 56. On Codex it stopped 54 and the rules 33. Reliability is 6 and not more, because three reviews each found new commands it misread. Differentiation is 5, because the gap is real but small.
- **C.** Needs approvals, a console, storage and adapters. Sondera and Microsoft have them.
- **D.** Good evaluation tools exist. Replay is one command inside B.
- **E.** Good open-source gateways exist, and the traffic is not there.
- **F.** The nearest base, provio, has no expiry, revocation or OpenCode. Adding them means maintaining a fork of a young Rust project. We could not run it to check (see [limitations](../evaluation/limitations.md)).
- **G.** Saves a repository. Ties the grant to that tool and its users.
- **H.** Honest and cheap. Leaves unattended runs with either everything or a rule list.
- **I.** The strongest enforcement of all. Never measured alone; the nearest figure is 7 (Claude Code) and 17 (Codex) of 58 permitted steps, where Codex cannot commit. It does not exist on OpenCode, and cannot say "this branch, until 18:00". It is a partner of B more than a rival.

B in practice takes a part of F (it reuses the agents' own hooks and sandboxes, and leaves approvals and budgets to other tools) and recommends I alongside.

## Sensitivity

When one weight changes, the others are scaled so that the total stays 100.

| Change | First | Second |
|---|---|---|
| Weights as given | B 6.10 | I 5.85 |
| All weights equal | B 5.89 | I 5.78 |
| Usefulness 40 | B 6.28 | I 5.88 |
| **Maintainability 25, cost 15** | **H 6.15** | B and I 6.07 |
| **Reliability 30** | **I 6.41** | B 6.08 |
| **Differentiation 0** | **I 6.53** | B 6.29 |
| **B's usefulness 5 and productivity 4** | **I 5.85** | B 5.50 |
| Every weight ±50 % and every score ±1 at random, 20,000 draws | B in 67 % | I in 31 % |

The lead of B is small, and three reasonable changes of weight end it. It rests on B being useful in real unattended runs, which this work could not measure. [The recommendation](final-recommendation.md) therefore names the result that would reverse it.

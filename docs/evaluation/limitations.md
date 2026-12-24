# What the evaluation does not show

1. **No proof of value in real work.** Not one real unattended night has been run under the guard. This is the most important gap; the [two-week trial](../strategy/final-recommendation.md) is there to close it.
2. **The model is scripted.** The benchmark cannot say how often a real model tries something forbidden, or whether it copes with a refusal. Three short live runs, two with Claude (Haiku) and one with Codex, each fixed a bug, tested, committed and were refused a push. In one the granted branch was pushed and `main` refused. Three runs prove that it works, and nothing about rates. OpenCode ran with the scripted model only.
3. **The scenarios come from our side.** 24 scenarios written by agents that worked on this project. After the first run they are no longer blind.
4. **The native rules are one attempt.** An expert might write better ones, that stop less useful work.
5. **The sandbox alone was not measured.** Its arm includes the native rules. The nearest figure for its own cost is Morpheus with and without it: 7 calls on Claude Code, 17 on Codex.
6. **No third-party guard was run.** What is said about provio, agentjail, Tenuo and others comes from their documents and source.
7. **One machine, one day.** WSL2, 16 processors, three agent versions. macOS is untested. Vendors change hook contracts.
8. **Stubs instead of services.** In the sandbox arms a stub cannot write its log, which stands in for a closed network. A sandbox that allows some hosts would let more through.
9. **Latency was measured on an idle machine.** With many agents in parallel it is higher.
10. **Little is known about other people's use.** That coding agents hardly use MCP comes from one developer's sessions, which are private and not published. Someone with many MCP tools might want the proxy.
11. **The shell reader is incomplete by nature.** See [trust boundaries](../architecture/trust-boundaries.md).

# Architecture before the redesign

Kept for comparison: commit `06dd8f7`. What replaced it is in [target-architecture.md](target-architecture.md).

```mermaid
flowchart LR
  U[User's sentence] --> P[Parser, model] --> V[Validator] --> C[Clarifier, model] --> D[Decision engine] --> I[IBAC tuples] --> E[Executor]
  A[Coding agent] -->|MCP calls: very few| X[MCP proxy]
  X --> L0[Level 0: task grant] --> L1[Level 1: risk rules] --> L2[Level 2: coherence, model] --> S[MCP server]
  A -->|Shell, files, web: nearly all| O[This machine]
  X --> J[(Audit log)]
  D --> J
```

The two halves shared an audit log and nothing else. The arrow that mattered, from the agent straight to the machine, passed no check.

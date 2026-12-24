# Before the redesign

Measured on commit `06dd8f7`, Linux on WSL2, Python 3.11.

| | |
|---|---|
| Tests | 351: 339 passed, 2 failed, 10 skipped. 44 s |
| Failures | 12.2 and 12.3: the OpenAI key was not valid |
| Skips | 13.x: need a backend on port 8000 |
| Front end | Type check and build passed |
| ruff, mypy | 194 and 30 findings. Neither was configured |
| Proxy start, memory | 1.01 s, 84 MB |

| Latency per MCP call, ms | P50 | P95 | P99 |
|---|---|---|---|
| Directly to the server | 0.99 | 1.27 | 1.49 |
| Through the proxy, REST | 2.55 | 3.68 | 5.23 |
| Through the proxy, MCP | 4.21 | 6.12 | 7.85 |

**Coverage:** MCP calls only. Coding agents do nearly all their work through the shell and file tools, which it does not see.

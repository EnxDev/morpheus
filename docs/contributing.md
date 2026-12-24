# Contributing

Until it is merged, this version is on the branch `feat/strategic-redesign`.

```bash
git clone -b feat/strategic-redesign https://github.com/EnxDev/morpheus.git && cd morpheus
python3 -m venv morpheus/.venv
morpheus/.venv/bin/pip install -r morpheus/requirements.txt
cd morpheus && .venv/bin/python tests/run_all_tests.py
```

The guard itself (`morpheus/guard`, `bin/morpheus`) needs only Python 3.10 or later and no package. The requirements are for the MCP proxy and the tests. The tests need no network, model or key.

| Path | Holds |
|---|---|
| `morpheus/guard/` | Run grants for coding agents: shell reader, classifier, grant store, hook, launcher, replay |
| `morpheus/policies/task_authority.py` | The grant itself. Shared by the guard and the proxy |
| `morpheus/proxy/`, `controls.py`, `audit/`, `llm/` | The MCP proxy. Frozen: fixes only |
| `morpheus/tests/` | One file per layer. Read the Tests section of [CLAUDE.md](../CLAUDE.md) before adding one |
| `bench/` | Labelled commands, real-agent benchmark, latency. See [methodology](evaluation/methodology.md) |

A change to what the guard allows needs a line in [capabilities.md](operations/capabilities.md), a case in `bench/cases.json` or `bench/review-cases.json` that failed before, and a CHANGELOG entry. Code and commit rules are in [CLAUDE.md](../CLAUDE.md).

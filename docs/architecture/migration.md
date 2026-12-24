# Migration

Nothing moves by itself, and nothing on disk is converted.

| You used | Do this |
|---|---|
| The MCP proxy | Nothing. Same flags, endpoints and tests. Its documents are in [docs/proxy](../proxy/mcp-proxy.md) |
| `python proxy/http_proxy.py --capability-map` for a coding agent | Prefer `morpheus run -- claude …`. It also sees the shell and files. Keep the proxy if the agent has MCP tools only |
| `resources` in a task grant | Still works. `scopes` limits one capability only |
| `"resources": "repo:*"`, a string | Now refused. Write a list. The string used to allow everything |
| `morpheus.sdk`, `main:app`, `/api/*`, `mcp_server.py`, IBAC, the React tester, the HR demo | Removed, without a replacement. Stay on commit `06dd8f7` |

## Going back

```bash
git switch --detach 06dd8f7   # look at it, or run it
git revert <removal commit>        # bring the old code back beside the new
```

The removal is one commit: `git log --oneline --grep "remove the intent pipeline"`.

To stop using the guard, stop typing `morpheus run`. It writes to no agent's settings. Its records are in `~/.local/state/morpheus`, which can be deleted.

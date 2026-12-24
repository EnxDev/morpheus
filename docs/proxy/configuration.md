# Proxy configuration

For the MCP proxy only. `morpheus run` is configured in [docs/operations/configuration.md](../operations/configuration.md).

## Audit Configuration

Set `MORPHEUS_AUDIT_FILE` to enable file-based audit logging:

```bash
export MORPHEUS_AUDIT_FILE=/var/log/morpheus/audit.jsonl
python morpheus/proxy/http_proxy.py --real-server http://localhost:5010
```

The file sink:
- Creates the file if it doesn't exist
- Appends atomically (one JSON line per event)
- Rotates at 10MB (keeps 5 archive files)
- Survives server restarts (append mode)

## HTTP Proxy Configuration

The HTTP proxy at `morpheus/proxy/http_proxy.py` exposes the proprietary
REST surface (`/proxy/*`) and the MCP streamable-HTTP server endpoint
(`/mcp/`) on the same FastAPI app. It speaks two downstream wire formats
to the real MCP server it sits in front of.

### CLI flags

| Flag | Description | Default |
|---|---|---|
| `--real-server URL` | Downstream MCP server URL | `http://localhost:5010` |
| `--port N` | Port for the HTTP proxy | `5020` |
| `--transport {plain_jsonrpc,streamable_http}` | Downstream wire format | `plain_jsonrpc` |
| `--mcp-path PATH` | Path to mount the upstream MCP server endpoint | `/mcp/` |
| `--mcp-stateless` | Run the upstream MCP server in stateless mode | off (stateful) |
| `--no-admin-mcp-tools` | Suppress the three management tools on the MCP surface | off (exposed) |

### Environment variables

Each CLI flag has an env-var fallback. The CLI value wins if both are set.

| Env var | Type | Default | Equivalent flag |
|---|---|---|---|
| `MORPHEUS_REAL_SERVER` | URL string | `http://localhost:5010` | `--real-server` |
| `MORPHEUS_PROXY_PORT` | integer | `5020` | `--port` |
| `MORPHEUS_PROXY_KEY` | string | empty (dev mode) | — (auth header value) |
| `MORPHEUS_ADMIN_KEY` | string | empty | — (operator auth header value) |
| `MORPHEUS_DOWNSTREAM_TRANSPORT` | `plain_jsonrpc` \| `streamable_http` | `plain_jsonrpc` | `--transport` |
| `MORPHEUS_MCP_PATH` | path | `/mcp/` | `--mcp-path` |
| `MORPHEUS_MCP_STATELESS` | truthy (`1`/`true`/`yes`/`on`) | empty (stateful) | `--mcp-stateless` |
| `MORPHEUS_NO_ADMIN_MCP_TOOLS` | truthy (`1`/`true`/`yes`/`on`) | empty (exposed) | `--no-admin-mcp-tools` |

When `MORPHEUS_PROXY_KEY` is empty, the REST routes are open (dev mode).
When set, they require either `X-Proxy-Key: <key>` or
`Authorization: Bearer <key>` on every request, and a mismatched key gets
HTTP 401.

`/mcp/` follows the same rule only when the proxy runs without
`--capability-map`. With a capability map, `/mcp/` accepts only per-run
bearer tokens from `POST /proxy/runs`, and `MORPHEUS_PROXY_KEY` gets 401
there. See
[Run grants for unattended agents](mcp-proxy.md#run-grants-for-unattended-agents).

`MORPHEUS_ADMIN_KEY` is the operator's key. It alone authorizes the
control-plane writes: `POST`/`DELETE`/`GET /proxy/runs`,
`POST`/`DELETE /proxy/task-authority`,
`POST /proxy/intent`, and `/proxy/call` with a `controls_active`
override. It also passes the agent-level REST checks, so the operator
can read `/proxy/audit` with it. `/mcp/` never accepts it.
Give an agent a run token, or `MORPHEUS_PROXY_KEY` when there is no
capability map, and never the operator key. When
`MORPHEUS_PROXY_KEY` is set and `MORPHEUS_ADMIN_KEY` is not, those
writes return 403. Equal keys are a startup error (exit 2).

### Examples

```bash
# Dev mode (no key), default downstream, default upstream MCP path
python proxy/http_proxy.py --real-server http://localhost:5010

# Production-style: keyed auth, streamable-HTTP downstream, custom MCP mount path
MORPHEUS_PROXY_KEY=<agent-secret> MORPHEUS_ADMIN_KEY=<operator-secret> \
  python proxy/http_proxy.py \
  --real-server http://localhost:5008/mcp \
  --transport streamable_http \
  --mcp-path /agents/mcp/

# Suppress the three admin MCP tools (proxy-only client surface)
python proxy/http_proxy.py --real-server http://localhost:5010 --no-admin-mcp-tools
```

See [MCP Proxy](mcp-proxy.md) for the proxy's architecture and
[streamable-http-upstream.md](streamable-http-upstream.md) for the
upstream endpoint design.

## MCP Proxy Risk Patterns

Default risk classification patterns:

| Risk Level | Patterns |
|-----------|----------|
| High | `delete_*`, `remove_*`, `drop_*`, `destroy_*`, `purge_*` |
| Medium | `send_*`, `create_*`, `update_*`, `write_*`, `post_*`, `approve_*`, `request_*`, `export_*` |
| Low | `get_*`, `list_*`, `read_*`, `fetch_*`, `search_*`, `query_*`, `view_*` |

Custom policies can override defaults. See [MCP Proxy](mcp-proxy.md) for details.

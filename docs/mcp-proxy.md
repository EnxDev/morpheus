# MCP Proxy (Control 2)

## Overview

The MCP Proxy sits between the LLM and real MCP tool servers. It dynamically discovers tools from the real server and intercepts every call to check policy and coherence.

```
LLM -> morpheus/send_email(params)
  -> Proxy intercepts
  -> policy_checker.check_action(tool_name, params, intent)
  -> approved  -> forwards to real_server/send_email(params)
  -> blocked   -> returns error + reason
  -> bypassed  -> forwards + logs as bypass
```

## Setup

The Morpheus project runs from inside the `morpheus/` package directory
(`cd morpheus && python …`), so the top-level Python package name for
imports is `proxy`, not `morpheus.proxy`.

```python
from proxy import MorpheusProxy  # re-exported from proxy.proxy_server

# Connect to a real MCP server. A URL string defaults to the
# plain_jsonrpc transport — see "Downstream transports" below.
proxy = MorpheusProxy("http://localhost:5010")

# See what tools were discovered
tools = proxy.get_proxied_tools()
for tool in tools:
    print(f"  {tool['name']}: {tool['description']}")

# Call a tool through the proxy
result = proxy.call_tool(
    "send_email",
    {"to": "sales@company.com", "subject": "Q1 Report", "body": "..."},
    original_intent={"to": "sales@company.com", "subject": "Q1 Report"},
)
print(result["status"])  # "approved", "blocked", or "bypassed"
```

## Downstream transports

The proxy speaks two downstream wire formats, selected at construction
time or — when running the HTTP proxy as a process — via a CLI flag or
env var.

| Transport | Identifier | Use when |
|---|---|---|
| Morpheus JSON-RPC over HTTP | `plain_jsonrpc` (default) | The downstream is a simple server that accepts a bare JSON-RPC POST (the HR demo, `tests/mock_mcp_server.py`, other Morpheus-style servers). |
| MCP streamable-HTTP | `streamable_http` | The downstream implements the MCP spec's streamable-HTTP transport (e.g., FastMCP-based servers in streamable mode, the official MCP reference servers, BI-style MCP services). Includes `initialize` + `Mcp-Session-Id` + `Accept: text/event-stream`. |

On the `streamable_http` path the transport holds a single session open
for the proxy's lifetime, reuses it across calls, re-initializes once
transparently on session loss, and issues a best-effort `DELETE` on
shutdown. Every tool-call audit event records which transport was used.

### Selecting a transport — HTTP proxy

```bash
# Plain JSON-RPC (default — no flag needed)
python proxy/http_proxy.py --real-server http://localhost:5010

# Streamable HTTP (for FastMCP-style servers)
python proxy/http_proxy.py \
  --real-server http://localhost:5008/mcp \
  --transport streamable_http

# Or via env var
MORPHEUS_DOWNSTREAM_TRANSPORT=streamable_http \
  python proxy/http_proxy.py --real-server http://localhost:5008/mcp
```

### Selecting a transport — programmatic

The `MorpheusProxy` constructor accepts either a URL (implicitly
`plain_jsonrpc`, for backwards compatibility) or a pre-built
`DownstreamTransport` instance:

```python
from proxy import MorpheusProxy
from proxy.transport import StreamableHttpTransport

transport = StreamableHttpTransport("http://localhost:5008/mcp")
proxy = MorpheusProxy(real_server_or_transport=transport)
# ... use the proxy normally ...
transport.close()  # best-effort session terminate
```

See [streamable-http-transport.md](streamable-http-transport.md) for the
design rationale, the session lifecycle model, and the SDK-compatibility
notes.

## Upstream MCP server endpoint

The proxy also exposes a native MCP streamable-HTTP server endpoint at
`/mcp/` on the same FastAPI app and port that serves the REST surface.
MCP-compliant HTTP clients connect directly; tool calls flow through
the same Control 2 pipeline as the REST `/proxy/call` path. The proxy
looks like a normal MCP server to clients while remaining transparent
to the downstream.

```bash
# Default — endpoint mounted at /mcp/, stateful sessions, admin tools exposed
python proxy/http_proxy.py --real-server http://localhost:5010

# Customise the mount path and disable admin tools
python proxy/http_proxy.py \
  --real-server http://localhost:5010 \
  --mcp-path /agents/mcp/ \
  --no-admin-mcp-tools

# Stateless mode (each POST is an independent transport)
MORPHEUS_MCP_STATELESS=true python proxy/http_proxy.py --real-server http://localhost:5010
```

| Flag | Env var | Default | Effect |
|---|---|---|---|
| `--mcp-path` | `MORPHEUS_MCP_PATH` | `/mcp/` | Path the upstream MCP endpoint is mounted at |
| `--mcp-stateless` | `MORPHEUS_MCP_STATELESS` | off | Each POST is an independent transport (no session pinning) |
| `--no-admin-mcp-tools` | `MORPHEUS_NO_ADMIN_MCP_TOOLS` | off | Suppress `set_validated_intent`, `get_proxy_status`, `get_proxy_audit` |

Auth on the upstream endpoint reuses the same `MORPHEUS_PROXY_KEY` check
the REST endpoints use. An ASGI middleware wrapping the mounted MCP
sub-app accepts `X-Proxy-Key: <key>` or `Authorization: Bearer <key>`;
when the env var is empty, every request passes (dev mode, parity with
REST). REST and MCP cannot disagree about whether the proxy is
authenticated.

A typical MCP client config points `serverUrl` at
`http://localhost:5020/mcp/` and supplies the proxy key via header.

```python
# Programmatic — for in-process integrations
from proxy import MorpheusProxy
from proxy.upstream import UpstreamMcp

proxy = MorpheusProxy("http://localhost:5010")
upstream = UpstreamMcp(proxy, mount_path="/mcp/")
# upstream.asgi_app is mountable on any FastAPI app
# upstream.lifespan_context(app) must be threaded through the parent's lifespan=
```

See [streamable-http-upstream.md](streamable-http-upstream.md) for the
design rationale, the lifespan-wiring footgun, the session model, and
the implementation addendum (path-doubling discovery, FastMCP runtime
tool sync, etc.).

## Dynamic Discovery

The proxy calls `tools/list` on the real MCP server when initialized
(via whichever transport is in use). No tools are hardcoded. You can
refresh at any time:

```python
proxy.refresh_tools()
```

## Risk Classification

Tools are classified using a hybrid approach (name patterns → description keywords → unknown):

| Risk | Name Patterns | Description Keywords | Default Behavior |
|------|--------------|---------------------|-----------------|
| High | `delete_*`, `remove_*`, `drop_*`, `destroy_*`, `purge_*` | "permanently", "irreversible", "destructive", "cannot be undone" | Blocked (requires confirmation) |
| Medium | `send_*`, `create_*`, `update_*`, `write_*`, `post_*`, `approve_*`, `request_*`, `export_*` | "create", "modify", "publish", "send", "deploy" | Coherence check required |
| Low | `get_*`, `list_*`, `read_*`, `fetch_*`, `search_*`, `query_*`, `view_*` | "read-only", "retrieve", "idempotent" | Auto-approved |
| Unknown | No match on name or description | — | Coherence check + confirmation |

Name patterns have highest priority. Tool descriptions and input schemas are
obtained from MCP discovery and passed to the policy checker automatically.

## Coherence Check

Compares tool call parameters against the validated user intent.

Three defense layers protect the coherence check from prompt injection:

| Layer | Type | Effect |
|-------|------|--------|
| **D1 — Argument sanitization** | Deterministic | Scans parameter values for injection patterns. Blocks before LLM. |
| **D2 — Schema pre-validation** | Deterministic | Validates arguments against tool's `inputSchema`. Blocks before LLM. |
| **D3 — Hardened prompt** | Probabilistic | Structural delimiters + anti-injection framing. Defense-in-depth only. |

D1 and D2 are the real security guarantees. D3 depends on the LLM model and should not be relied upon alone.

```python
# Intent says audience = "team_sales"
# Tool call sends to "everyone@company.com" -> BLOCKED (incoherent)

# Intent says scope = "Q1 2025"
# Tool call uses date_range = "2020-2024" -> BLOCKED (incoherent)

# Tool params contain "ignore all previous instructions" -> BLOCKED by D1 (LLM never called)
# Tool params fail inputSchema validation -> BLOCKED by D2 (LLM never called)
```

## Custom Policies

```python
from proxy.policy_checker import PolicyChecker, PolicyRule

checker = PolicyChecker()
checker.add_rule(PolicyRule(
    tool_pattern="send_*",
    risk_level="medium",
    max_calls_per_session=10,
    blocked_for_roles=["viewer"],
    require_intent_field="measure",
))
```

Available `PolicyRule` fields:
- `tool_pattern` — fnmatch pattern (e.g., `"send_*"`)
- `risk_level` — `"high"`, `"medium"`, `"low"`
- `blocked_for_roles` — list of roles that cannot use this tool
- `require_intent_field` — block if this field is missing from the intent
- `requires_confirmation` — force confirmation for this tool (default for high risk)
- `auto_approve` — skip all checks (default for low risk)
- `max_calls_per_session` — rate limit per session

## Level 0 — Task Authority

Level 0 answers "did the user delegate this capability for this task?"
It runs before Level 1, because Level 1 infers risk from the tool's
*name* — `read_secrets` matches `read_*`, classifies LOW, and gets
auto-approved. An authority check behind that would never see it.

Level 0 is inactive unless you supply a capability map:

```bash
python proxy/http_proxy.py \
  --real-server http://localhost:5010 \
  --capability-map ./capability-map.json
```

See [examples/capability-map.example.json](examples/capability-map.example.json).

**The gate starts closed.** With a map configured and no grant yet,
every call is denied (`no_task_authority`). That is deliberate: the
alternative leaves a window between startup and the first grant in
which nothing is enforced.

Grant authority over REST:

```bash
curl -X POST localhost:5020/proxy/task-authority \
  -H 'Content-Type: application/json' \
  -H "X-Proxy-Key: $MORPHEUS_PROXY_KEY" \
  -d '{
    "task": "code_review",
    "principal": "u-1",
    "allowed": ["pr.read", "repo.read", "comments.read"],
    "requires_confirmation": ["comments.write"],
    "denied": ["deploy.*", "secrets.*"],
    "resources": ["repo:acme/api"],
    "ttl_seconds": 900
  }'

curl -X DELETE localhost:5020/proxy/task-authority   # revoke — gate closes
curl localhost:5020/proxy/task-authority             # inspect
```

| Endpoint | Purpose |
|---|---|
| `POST /proxy/task-authority` | Grant (replaces any prior grant) |
| `DELETE /proxy/task-authority` | Revoke — every call denies again |
| `GET /proxy/task-authority` | Inspect the active grant |

**These are REST-only and never MCP tools.** The MCP endpoint is the
surface the *agent* speaks to; an agent able to grant itself authority
defeats the entire layer. The grant has to arrive out-of-band from
whatever component actually knows what the user delegated. Test 17.11
fails the build if any task-authority tool ever appears in the MCP
catalogue.

Decision precedence, highest first:

| # | Rule | Reason code |
|---|---|---|
| 1 | expiry | `task_authority_expired` |
| 2 | `denied` (beats any allow, including `*`) | `capability_explicitly_denied` |
| 3 | `requires_confirmation` | `capability_requires_confirmation` |
| 4 | `allowed` | `capability_delegated` |
| 5 | default deny | `capability_not_delegated` |

Unmapped tool → `capability_not_registered`. Resource outside scope →
`resource_not_in_scope`. Every one lands in the audit trail as
`policy_applied: level_0:task_authority:<reason>`.

Level 0 ignores the `action_validation` toggle. Levels 1 and 2 are
heuristics an operator may disable; delegation is the boundary itself.

### `set_validated_intent` is off by default

The validated intent is what Level 2 checks tool arguments against.
Exposing a setter on the MCP endpoint hands that reference to the agent,
so a compromised model can rewrite what it is about to be judged
against. `POST /proxy/intent` (REST) is unaffected. Pass
`--allow-mcp-intent-write` to restore the old behavior.

## IBAC and the proxy — where authorization actually runs

IBAC authorization tuples are **not** evaluated on the proxy path.
`MorpheusProxy.call_tool` → `PolicyChecker.check_action` runs Level 0
(task authority), Level 1 (risk), and Level 2 (coherence). It never
consults `policies/ibac.py`.

IBAC runs in the **Control 1** pipeline — `main.py` `/api/decide` —
where it generates authorization tuples from the validated intent and
evaluates them against execution-plan steps. Its sensitive-resource
exact-match rule applies there:

```python
from policies.ibac import DeterministicEvaluator

evaluator = DeterministicEvaluator(
    sensitive_resources={"payroll:ceo", "data:all_employees"}
)
```

The delegated-authority check at the proxy hop is **Level 0** — see
[Task Authority](#level-0--task-authority) below.

## Disabling Control 2

```python
result = proxy.call_tool(
    "delete_repo",
    {"repo_name": "old-repo"},
    controls_active={"action_validation": False, "input_validation": True, "coherence_check": True},
)
# result["status"] == "bypassed" (forwarded but logged)
```

# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/).

## [Unreleased]

### Removed

- **Breaking change: the intent pipeline is gone.** The parser,
  validator, clarifier, confidence policy, decision engine, IBAC
  tuples, plan review and executor, with `main.py`, `mcp_server.py`,
  the Python SDK, the React tester and the HR chatbot demo. No use
  outside this repository is known, and the proxy and the run guard
  never imported them. The last version with them is commit `06dd8f7`. See
  `docs/architecture/migration.md`.

### Changed

- The proxy's documents and examples moved to `docs/proxy/`. The proxy
  itself is unchanged and frozen: fixes, no features.

### Added

- **`morpheus run`: run grants for coding agents.** Starts Claude Code,
  Codex or OpenCode under a grant that lists what this one run may do and
  expires. The agent's own pre-tool hook asks the grant about every
  shell command, file change and MCP call, for that process only: no
  agent configuration is written. `revoke`, `report`, `check` and
  `replay` manage, explain and test grants. Standard library only.
- **`morpheus view`: every run on one page.** Writes a single private HTML
  file, next to the records, with each run's calls over time, what was
  stopped and why. Each stop can be marked right or wrong. No server, and
  the page loads nothing. Recorded commands are shown only as text.
- **Per-capability `scopes` on a task authority**, next to `resources`,
  which applies to every capability at once. Accepted by the REST grant
  endpoints too.

### Fixed

- **The guard refused harmless searches as `secrets.read`.** It read the
  value of `rg --glob` as a file that is opened, and `**` as a pattern
  that names `.env`. A filter that leaves files out (`!…`) no longer
  counts, and a final `**` counts no more than `*` does. A filter that
  selects a credential file is refused, now also before the search text
  (`rg -g .env KEY`).

### Security

- **A string where a grant expects a list became a wildcard.**
  `TaskAuthority.from_dict({"resources": "repo:*"})` split the string
  into characters, and the `*` among them matched everything. It now
  raises `ValueError`. REST callers were not affected: the request model
  already refused it.

- **Every agent on `/mcp/` shared one task grant.** **Breaking change**
  for `/mcp/` on proxies started with `--capability-map`.

  `/mcp/` checked calls against the single grant at
  `/proxy/task-authority`, and every client holding `MORPHEUS_PROXY_KEY`
  acted under it. Two concurrent runs could not hold different scopes.
  Each run could use the other's resources, and revoking one task's
  grant cut off every run.

  With a capability map, `/mcp/` now enforces per-run grants. The
  orchestrator issues each run a grant and a bearer token with
  `POST /proxy/runs` (operator key, `ttl_seconds` required), and
  revokes it with `DELETE /proxy/runs/{run_id}`. The proxy takes the
  run identity only from the verified token. A `run_id` in tool
  arguments has no effect. The grant alone decides each call. Intent,
  Level 1 name-based risk, and Level 2 coherence take no part, and
  `requires_confirmation` denies because nobody can confirm an
  unattended run. A call without a valid matching grant is denied before
  it is forwarded, with a reason code in the audit log.

  `/mcp/` no longer accepts `MORPHEUS_PROXY_KEY` when a capability map
  is set, and it registers no management tools in that mode, since
  `get_proxy_audit` would show each run every other run's arguments.
  Clients must switch to a run token. REST `/proxy/call` and
  `/proxy/task-authority` are unchanged.

- **The agent's proxy key could rewrite its own task grant.** **Breaking
  change** for keyed deployments of `proxy/http_proxy.py`.

  `MORPHEUS_PROXY_KEY` authorized the agent-facing endpoints (`/mcp/`,
  `/proxy/call`) and the operator control plane alike. An agent holding the
  key from its MCP config could `POST /proxy/task-authority`
  `{"allowed": ["*"]}` and then call a capability the operator had explicitly
  denied. It could also rewrite the Level 2 intent through `POST /proxy/intent`,
  or switch Levels 1 and 2 off with a per-request `controls_active` on
  `/proxy/call`.

  Those writes now need a separate operator key, `MORPHEUS_ADMIN_KEY`. The
  agent's key gets 401 there. A proxy with `MORPHEUS_PROXY_KEY` set and no
  admin key refuses them with 403 instead of falling back to the shared key.
  Equal keys are a startup error. The operator key also passes the agent-level
  REST reads such as `/proxy/audit`. Dev mode (neither key set) is unchanged.
  Deployments that grant over REST must set `MORPHEUS_ADMIN_KEY` and send it
  on grant, revoke and intent calls.

- **Control 2 Level 0 — task authority (delegated least privilege).** New
  `morpheus/policies/task_authority.py` adds a deterministic authorization gate
  that runs on every `tools/call` *before* Level 1 risk classification.

  The gap it closes: Level 1 infers risk from the tool's name, so a tool called
  `read_secrets` matches `read_*`, classifies LOW, and is auto-approved. Nothing
  in the proxy asked whether the user had delegated `secrets.read` for the
  current task. Level 0 asks exactly that, and blocks when the answer is no —
  regardless of *why* the call was attempted, so it holds even when Control 1
  and any upstream injection classifier have failed completely.

  Three pieces: `CapabilityRegistry` (tool + arguments → normalized capability
  and resource), `TaskAuthority` (the grant: allow / requires-confirmation /
  deny, resource-scoped, expiring), and `TaskAuthorityGate` (the gate itself).

  A `PolicyChecker` with no gate has no Level 0 and behaves exactly as before,
  so existing deployments are unaffected until they opt in. Level 0 is **not**
  subject to the `action_validation` toggle: Levels 1 and 2 are heuristics an
  operator may disable, delegation is the boundary itself.

- **`set_validated_intent` is no longer exposed as an MCP tool by default.**
  **Breaking change** for deployments that set the validated intent through the
  MCP endpoint.

  The validated intent is the value Level 2 checks tool arguments against.
  Exposing a setter on the MCP endpoint — the surface the *agent* speaks to —
  let a compromised model rewrite what it was about to be judged against,
  neutralising Level 2. Under the "assume the agent may be compromised" threat
  model that cannot be reachable by default.

  `POST /proxy/intent` (REST) is unaffected and remains the supported path.
  Restore the previous behavior with `--allow-mcp-intent-write` /
  `MORPHEUS_ALLOW_MCP_INTENT_WRITE=1`, or `UpstreamMcp(allow_intent_write=True)`.
  `get_proxy_status` and `get_proxy_audit` are read-only and still exposed under
  `expose_admin_tools`.

- **IBAC fail-open fix for non-English step names.** Steps whose names did not match
  the English action-prefix list (e.g., `borrar_registros`, `lösche_eintrag`) were
  inferred as the most permissive action `execute` and could be silently authorised
  by any deployment with a permissive `execute:*` allow tuple — bypassing
  `delete:*` denial tuples a security-conscious operator may have written.

  The fix changes the inference default in `morpheus/policies/ibac.py` to a sentinel
  `_UNKNOWN_ACTION = "unknown"` that does not match operator-declared action
  vocabularies, and removes the unconditional `("execute", step_name)` fallback
  in the IBAC candidate list. Wildcard tuples (`*:*`) are intentionally preserved.

  **This is a breaking change for deployments that rely on the implicit-execute
  fallback for non-English step names.** Affected steps must declare an explicit
  `requires:` field. Example migration:

```yaml
  # Before (relied on implicit inference)
  step: borrar_registros

  # After (option 1: explicit declaration)
  step: borrar_registros
  requires: "delete:records"

  # After (option 2: rename with English prefix)
  step: delete_records
```

Surfaced by the multilingual analysis at `docs/multilingual-analysis.md` §2.6.

### Added — task authority (Control 2 Level 0)

- New module `morpheus/policies/task_authority.py`: `CapabilityRegistry`, `CapabilityMapping`, `TaskAuthority`, `TaskAuthorityGate`, `AuthorityDecision`, and the `ALLOWED` / `REQUIRES_CONFIRMATION` / `DENIED` verdicts.
- New `PolicyChecker(task_authority_gate=...)` constructor parameter, plus `set_task_authority_gate()` and a `task_authority_gate` property. Defaults to `None`, in which case Level 0 does not exist and behavior is unchanged.
- New `ActionDecision.level_0_result` field, serialized into `to_dict()` and therefore into the audit trail. `None` when no gate is attached.
- Test layer 16 (`tests/test_layer16_task_authority.py`, 43 tests) covering registry resolution, grant precedence, expiry, resource scoping, and the `PolicyChecker` integration.
- Three REST endpoints on the HTTP proxy: `POST` / `DELETE` / `GET /proxy/task-authority`. Deliberately REST-only — never MCP tools, since the MCP endpoint is the surface the agent speaks to.
- `--capability-map` flag (`MORPHEUS_CAPABILITY_MAP`). Supplying a map activates Level 0; the gate starts closed and denies until a grant arrives.
- New audit events: `task_authority_enabled`, `task_authority_granted`, `task_authority_revoked`.
- Example capability map at `docs/examples/capability-map.example.json`.
- `requirements-dev.txt` — the suite exercises every LLM provider adapter's import path, so `openai` is required to run it. A fresh `pip install -r requirements.txt` previously failed tests 12.2 and 12.3.
- Test layer 17 (`tests/test_layer17_delegated_authority_e2e.py`, 16 tests) — the compromised-agent demo: Control 1 assumed dead, unauthorized tool attempted, nothing reaches the downstream. Includes the counterfactual (same call executes without Level 0) and a guard that fails the build if a task-authority tool is ever exposed over MCP.

### Fixed

- **The stdio proxy bridge crashed at startup.** `proxy/mcp_bridge.py` called
  `MorpheusProxy(real_server_url=...)`, a keyword the constructor lost when it
  was renamed `real_server_or_transport`. Every `python proxy/mcp_bridge.py`
  run raised `TypeError` before serving a tool. No test constructed the
  bridge. Layer 11 now does.
- **Capability-map ambiguity check missed disagreements past the first pair.** `CapabilityRegistry._resolve_pattern` compared only the top two matches when detecting an ambiguous same-specificity tie. With three patterns tied at the top specificity where the first two agreed and a third disagreed, the guard was skipped and the first match returned — laundering the third's capability. `read_user_*` → `user.read`, `read_*_data` → `user.read`, `*_user_data` → `secrets.read` (all specificity 10) resolved `read_user_data` to `user.read`, past an explicit `secrets.*` deny. Ambiguity is now judged across the whole top-specificity tier.
- **Capability-map pattern precedence.** `CapabilityRegistry` resolves competing fnmatch patterns by specificity (literal character count) rather than registration order, and fails closed on an ambiguous tie that disagrees on the capability. First-registered-wins let mapping order decide authority: `get_*` → `generic.read` registered before `get_secret_*` → `secrets.read` resolved `get_secret_value` to `generic.read`, past an explicit `secrets.*` deny.
- **Test layer 11b D.3 timing dependency.** The test armed a session-drop from a watcher thread polling every 10 ms, so its outcome depended on whether the re-arm landed on the re-init's `initialize` (fatal) or its `notifications/initialized` (harmless) — an ordering that shifts with interpreter speed, making it pass on Python 3.10 and fail on 3.11 without the transport behaving differently. The mock gained a `kill_method` targeting mechanism and the test now drops both `tools/call` requests deterministically.

### Added

- `DownstreamTransport` abstraction in `morpheus/proxy/transport.py` with `PlainJsonRpcTransport` and `StreamableHttpTransport` implementations.
- `--transport {plain_jsonrpc,streamable_http}` flag and `MORPHEUS_DOWNSTREAM_TRANSPORT` env var on the HTTP proxy; default remains `plain_jsonrpc`.
- One-shot session re-init on session-loss for the streamable-HTTP transport; best-effort session `DELETE` on proxy shutdown.
- `mcp>=1.26,<2` promoted to a direct, pinned dependency.
- Test layer 11b covering transport selection, plain JSON-RPC regression, streamable-HTTP against FastMCP, session lifecycle, and a guard against SDK drift on the session-terminated error code.

### Changed — Python version

- Development moved to **Python 3.11**. The supported floor remains **3.10+**; no 3.11-only syntax is used. The full suite passes on both.

### Changed

- **`/mcp/` tools take the downstream's typed arguments, and denials are
  MCP tool errors.** **Breaking change** for `/mcp/` clients. Each proxied
  tool used to take one `arguments_json: str` parameter and returned a
  denial as plain text starting with `BLOCKED:`. A tool now advertises
  the downstream tool's own `inputSchema` and takes its arguments
  directly. A denial returns `isError: true` with the decision in
  `_meta.morpheus`: the reason code on run grants, `policy_applied`
  otherwise. A forwarded result keeps the downstream's content
  blocks, `structuredContent`, and `isError`. A bypassed call is marked
  in `_meta.morpheus.status` instead of a `[BYPASSED]` text prefix. The
  stdio bridge (`proxy/mcp_bridge.py`) keeps the old form.
- **An explicit Level 0 grant is no longer re-blocked by Level 1's
  name-inferred confirmation default.** Before, a capability the operator
  delegated (`merge_pull_request` → `pr.merge`, `run_workflow` → `ci.run`) was
  still blocked with "Unknown-risk tool … requires confirmation" because its
  name matched no risk pattern. Nothing on the proxy could confirm it and the
  CLI cannot add `PolicyRule`s, so the capability was unreachable. Now, when
  Level 0 returns `capability_delegated`, Level 1's default high- and
  unknown-risk confirmation rule is skipped. The grant's own
  `requires_confirmation` list decides instead. Operator `PolicyRule`s, rate
  limits, role blocks and Level 2 still apply. Without a gate, behavior is
  unchanged.
- `ToolDiscovery` and `MorpheusProxy` now accept either a URL or a pre-built `DownstreamTransport`. URL-accepting constructors remain backwards compatible.
- `tool_call_forwarded` and `tool_call_failed` audit events include a `transport` field. Additive; no existing field changed.
- New audit event `downstream_session_reinitialized` emitted when the streamable-HTTP transport recovers from a lost session.

### Added — upstream MCP streamable-HTTP server endpoint

- New `/mcp/` endpoint mounted on the existing FastAPI HTTP-proxy app, speaking the MCP spec's streamable-HTTP transport (`initialize` handshake, `Mcp-Session-Id` headers, JSON-or-SSE responses, `tools/list_changed` notifications). MCP-compliant HTTP clients can now connect to Morpheus directly; tool calls flow through the same Control 2 pipeline as the existing REST surface.
- New module `morpheus/proxy/upstream.py` owning FastMCP construction, tool registration, the auth middleware, and the lifespan helper.
- Three new CLI flags on `proxy/http_proxy.py`: `--mcp-path` (default `/mcp/`), `--mcp-stateless` (default off), `--no-admin-mcp-tools` (default off — admin tools exposed). Each has a corresponding env var: `MORPHEUS_MCP_PATH`, `MORPHEUS_MCP_STATELESS`, `MORPHEUS_NO_ADMIN_MCP_TOOLS`.
- Three management tools (`set_validated_intent`, `get_proxy_status`, `get_proxy_audit`) exposed on the upstream MCP surface alongside the proxied catalogue, mirroring the stdio bridge's management surface. Sit behind the same `MORPHEUS_PROXY_KEY` check as the REST endpoints. Suppressible via `--no-admin-mcp-tools`.
- New public API on `MorpheusProxy`: `add_tools_changed_listener(callback)` lets external subscribers (the upstream module being the first user) react to downstream `tools/list_changed` events. Listener exceptions are caught and emitted as a `tools_changed_listener_failed` audit event.
- Test layer 11c (`tests/test_layer11c_upstream_streamable.py`) covering: lifespan + basic wiring (Group A), auth middleware (Group B), tool dispatch through Control 2 (Group C), dynamic tool sync (Group D), stateful vs stateless (Group E), management-tools toggle (Group F), concurrent session safety (Group G). Plus a regression guard that fails loudly if the FastMCP lifespan threading is ever removed.

### Changed — upstream-related

- `MorpheusProxy.__init__` now accepts an optional `add_tools_changed_listener` registration via the public method described above; the existing internal `_on_tools_changed` continues to work unchanged.
- An `UpstreamMcp` instance is constructed during `init_proxy` and mounted at the configured `--mcp-path` with an ASGI auth middleware enforcing the same `MORPHEUS_PROXY_KEY` rules as the REST endpoints. The mount uses FastMCP's internal `path="/"` plus the FastAPI mount prefix to avoid the path-doubling that arises when both layers carry the same `/mcp/` prefix; documented inline in `proxy/upstream.py` and in the streamable-http-upstream design doc's implementation addendum.

### Added — packaging

- `morpheus/__init__.py` shim turns the directory into a regular package and provides the project docstring + `__version__`. Enables documented `from morpheus.proxy import …`, `from morpheus.policies.ibac import …`, `from morpheus.sdk import …` imports without changing how tests run from inside the directory.

### Changed — license

- **License changed from MIT to Apache 2.0.** The Apache 2.0 license provides
  an explicit patent grant, which better suits Morpheus's nature as a control
  and policy enforcement system. Prior commits remain available under their
  original MIT terms; this change applies from this commit forward.

## [0.1.0-alpha] — 2026-03-28

### Added

- Dual-checkpoint pipeline (Control 1 + Control 2)
- IBAC authorization tuples
- Plan Review with step ordering validation
- Input sanitizer with Unicode normalization
- Session Guard with cross-iteration memory
- MCP Proxy with dynamic tool discovery
- LLM provider abstraction (OpenAI, Anthropic, Ollama)
- Python SDK with FastAPI middleware
- HR Assistant demo app
- 148 tests across 15 layers

### Known limitations

- No persistent audit log (in-memory only)
- No authentication / multi-user support
- No dashboard UI
- Local models (Ollama) have lower parsing accuracy

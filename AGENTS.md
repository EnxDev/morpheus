# AGENTS.md

## System Identity

Morpheus is a runtime authorization layer for AI agents whose goal is
**task-scoped least privilege** across MCP tool calls.

> **Implementation status.** Control 2 Level 0 delivers this on the
> **HTTP proxy** (`proxy/http_proxy.py`), and is **opt-in**: start with
> `--capability-map` to activate it. On `/mcp/` the orchestrator issues
> one grant per run with `POST /proxy/runs`, each run authenticates with
> its own bearer token, and that grant is the only check. On REST
> `/proxy/call`, one process-wide grant from `POST /proxy/task-authority`
> applies to every caller, followed by Levels 1 and 2. Without a
> capability map there is no Level 0 and behavior is unchanged from
> before the layer landed.
>
> Not yet wired: `proxy/mcp_bridge.py` (stdio) and `mcp_server.py` both
> still construct a bare `PolicyChecker()`, so the stdio surfaces
> enforce Levels 1 and 2 only. The validated intent is process-global
> (`_validated_intent` in `http_proxy.py`, test 11c G.2). Run grants
> live in proxy memory, so a restart drops them and replicas do not
> share them.

**Problem being solved:**
Users delegate tasks, not their entire authority. An agent acting on
"review PR #123" typically inherits every permission its user holds —
including `secrets.read` and `deploy.*`. If indirect prompt injection,
MCP tool poisoning, hallucination, or a framework bug causes the model
to call one of those, the application backend will legitimately
authorize it, because the user really does hold that permission.

**What Morpheus adds:**

> Executable authority = user/application authority ∩ task-delegated authority

**Threat model:** assume the agent may be compromised. Morpheus does not
try to determine *why* a dangerous call was attempted. With a task
authority attached, a capability that was not delegated for the current
task is blocked regardless of the reason it was requested.

**Product boundary — Morpheus never replaces application authorization.**
RBAC/ABAC/OAuth remain the final authority on what the *user* may do.
Morpheus constrains what the *agent* may do for the current task, and
runs before the application's own checks, never instead of them.

```
Application security:  "What CAN the user do?"
Morpheus:              "What MAY the agent do for THIS task?"
```

The enforcement boundary is Control 2. Control 1 (intent parsing,
clarification, confidence scoring, coherence) is defense-in-depth that
improves safety and UX — it is not the security boundary, and it does
not need to hold for Control 2 to work.

```
# Without Morpheus
User -> LLM -> calls tools freely -> executes

# With Morpheus
User task -> [Control 1: is the intent clear and valid?]   (defense-in-depth)
          -> LLM
          -> [Control 2: was this delegated for the task?]  (security boundary)
          -> executes (or is blocked)
          -> Application RBAC/OAuth
```

Control 2 is designed to stay effective even if Control 1 and any
upstream prompt-injection classifier fail completely — its Level 0
decision depends on the task grant, not on anything the model produced.

---

## Core Principles

- **LLM proposes, system decides** — the model never chooses actions autonomously
- **Uncertainty must be explicit** — ambiguous fields are surfaced, not silently resolved
- **Confirmation before execution** — the system always shows the resolved intent before acting
- **All decisions must be explainable** — every action is traceable to a validated intent
- **Execution must be bounded** — timeouts, retries, and audit on every step
- **Domain-agnostic** — any domain can be registered; a generic Business Intelligence config ships as the default example

---

## Architecture

### Control 1 — Input Validation

Validates the user's intent before it reaches the model.

```
User Input (natural language)
  -> Sanitizer          (prompt injection defense)
  -> Parser             (LLM -> multi-hypothesis intent with confidence per field)
  -> Validator          (structural integrity + LLM YES/NO; descriptive at /api/parse — does not block)
  -> Confidence Policy  (threshold + ambiguity check per field; descriptive at /api/parse — does not block)
  -> Clarifier          (bounded loop, max iterations configurable)
  -> Confirmation       (show resolved intent to user — mandatory)
  -> validated intent
```

### Control 2 — Action Validation (MCP Proxy)

Validates what the model is about to do before the tool executes.

```
LLM -> tools/call morpheus/[tool_name]
            |
       MorpheusProxy
         Level 0: task authority (was this delegated for the task?)
         Level 1: deterministic checks (risk, rate limit, role, required fields)
         Level 2: LLM-assisted coherence check (optional)
            |
       approved  -> forwards to real_mcp_server/[tool_name]
       blocked   -> returns isError: true + reason to model
       bypassed  -> forwards + logs as deliberate bypass
```

The proxy is transparent to the model — it sees the same tool names and schemas.

On `/mcp/` with a capability map the diagram collapses to one step: the
calling run's grant decides, and Levels 1 and 2 never run. See
`RunGrants` under Level 0 below.

**Level 0 is the delegation boundary.** It runs first and is NOT subject
to the `action_validation` toggle. Levels 1 and 2 are heuristics about
how dangerous an operation *looks* and an operator may disable them;
Level 0 asks whether the user delegated the capability at all, and no
toggle should let an agent exercise authority it was never granted.

Order matters. Level 1 classifies risk from the tool's name, so a tool
named `read_secrets` matches `read_*` → `low` → auto-approved. Level 0
blocks it anyway when `secrets.read` was not delegated.

The converse holds too. When Level 0 returns `capability_delegated`,
Level 1's *default* confirmation rule (high and unknown risk) does not
re-block the call, because the name-inferred default would otherwise
override what the operator granted. To make a delegated capability ask
first, put it in the grant's `requires_confirmation`. Operator-added
`PolicyRule`s, rate limits, role blocks and Level 2 still apply. Putting the
authority check behind risk classification would never run for exactly
the reads that matter most.

### Control Toggles

Three independent toggles managed via `ControlManager` (`morpheus/controls.py`):

| Toggle               | Controls                         | Default |
| -------------------- | -------------------------------- | ------- |
| `input_validation`   | Control 1 (parsing + validation) | `true`  |
| `action_validation`  | Control 2 Level 1 (deterministic)| `true`  |
| `coherence_check`    | Control 2 Level 2 (LLM-assisted) | `true`  |

Every toggle change is logged in the audit trail with reason.

**Control 2 Level 0 has no toggle** — see the Control 2 section above.
It is enabled by attaching a `TaskAuthorityGate` to the `PolicyChecker`
and cannot be turned off by control state.

---

## Project Structure

```
morpheus/                          # Backend (Python)
  __init__.py                      # Package shim — exposes morpheus.X import paths
  main.py                          # FastAPI backend
  mcp_server.py                    # MCP server (stdio transport for desktop/IDE clients)
  controls.py                      # Control toggles manager
  audit/logger.py                  # Audit logging with pluggable sinks + secret redaction
  clarifier/clarifier.py           # Clarification logic + question generation
  decision_engine/engine.py        # Capability-based action selection + scoring
  domain/
    config.py                      # DomainConfig, FieldDefinition, CapabilityDefinition
    registry.py                    # DomainRegistry (register/get/list domains)
    default_bi.py                  # Default BI domain config
  execution/
    engine.py                      # Plan executor (timeout + retry)
    plan.py                        # Plan builder
    review.py                      # Plan review (structural + constraint + IBAC)
  intent/schema.py                 # DynamicIntent, Hypothesis (domain-agnostic)
  llm/
    provider.py                    # Abstract LLM provider + auto-detection
    anthropic.py                   # Anthropic provider (env: ANTHROPIC_API_KEY)
    openai.py                      # OpenAI provider (env: OPENAI_API_KEY)
    ollama.py                      # Ollama provider (local, no key)
  parser/
    parser.py                      # Query parser (LLM-assisted)
    sanitizer.py                   # Prompt injection defense
    coherence.py                   # Input/output coherence check
    session_guard.py               # Clarification anomaly detection
  policies/
    confidence_policy.py           # Low-confidence + ambiguity detection
    ibac.py                        # Intent-Based Access Control (authorization tuples)
    task_authority.py              # Control 2 Level 0: capability registry + task authority + gate
  proxy/
    proxy_server.py                # MorpheusProxy (MCP proxy implementation)
    policy_checker.py              # Control 2: PolicyChecker (L1 + L2)
    discovery.py                   # Dynamic tool discovery from real MCP servers
    transport.py                   # Downstream transports: plain_jsonrpc + streamable_http
    upstream.py                    # Upstream MCP streamable-HTTP server endpoint (/mcp/)
    mcp_bridge.py                  # Standalone MCP proxy bridge (stdio transport)
    http_proxy.py                  # HTTP proxy service (REST + /mcp/ on one FastAPI app)
  sdk/
    client.py                      # Python HTTP client (MorpheusClient)
    types.py                       # Pydantic response models
    adapters/fastapi_middleware.py  # FastAPI middleware integration
  validator/validator.py           # Intent validation (deterministic + structural)
  tests/
    test_cases.py                  # Test cases
    mock_mcp_server.py             # Mock MCP server for proxy testing
    test_layer11_proxy_server.py   # Proxy server + discovery + listener API
    test_layer11b_streamable_http.py # Downstream streamable-HTTP transport
    test_layer11c_upstream_streamable.py # Upstream MCP /mcp/ endpoint
    test_layer16_task_authority.py # Level 0: registry, authority, gate, checker integration
    test_layer17_delegated_authority_e2e.py # compromised-agent demo + grant surface

src/                               # Frontend (React 19 + TypeScript + Vite)
  App.tsx                          # Routes: / (Pipeline Tester), /config (Domain Configurator)
  components/
    QueryInput/                    # Query input + submit
    PipelineTracker/               # Animated pipeline step tracker
    IntentDisplay/                 # Per-field confidence bars
    ClarificationPanel/            # Bounded clarification loop
    ConfirmationStep/              # Mandatory intent confirmation
    AuditLog/                      # Event log, exportable as JSON
    DomainConfigurator/            # Domain config editor (fields, capabilities, prompts)
  hooks/
    usePipeline.ts                 # Pipeline state machine + API calls
    useDomains.ts                  # Domain management

docs/                              # Documentation
  api-reference.md
  architecture.md
  configuration.md
  mcp-proxy.md
  streamable-http-transport.md     # Downstream transport design
  streamable-http-upstream.md      # Upstream /mcp/ endpoint design
  multilingual-analysis.md         # Language-coupling audit
  roadmap.md
  sdk.md
  sdk-notes-phase2.md              # MCP SDK reconnaissance (frozen artifact)
  examples/
    basic_pipeline.py
    custom_domain.py
    fastapi_integration.py
    mcp_proxy_setup.py
```

---

## Intent Schema

Every field is a list of hypotheses, each with a confidence score.
The parser never returns a single truth — it returns candidates.

```python
@dataclass
class Hypothesis:
    value: str | None
    confidence: float  # 0.0 - 1.0

class DynamicIntent:
    """Domain-agnostic intent. Fields are defined by the domain config."""
    _fields: tuple[str, ...]
    _data: dict[str, list[Hypothesis]]
```

Fields, thresholds, weights, and priorities are all defined per domain via `DomainConfig`.

---

## Domain System

Domains are registered via code or HTTP API. Each domain defines:

- **Fields** — what the parser extracts (name, threshold, weight, priority, fallback question, examples)
- **Capabilities** — what actions are available (field weights, min score, match_fields)
- **Execution plans** — step sequences per action (type, timeout, retry)
- **Parser prompt** — domain-specific LLM prompt template
- **Clarification policy** — max iterations, priority order, fallback behavior

```python
from morpheus.domain.config import DomainConfig, FieldDefinition, CapabilityDefinition
from morpheus.domain.registry import DomainRegistry

config = DomainConfig(name="my_domain", ...)
DomainRegistry.register(config, default=True)
```

Or via API: `POST /api/domains/register`

### Semantic Action Matching (`match_fields`)

Each capability can declare `match_fields` — a map of field names to expected values. The decision engine uses these to select the right action:

```python
CapabilityDefinition(
    action="query_payroll",
    field_weights={"action_type": 1.0, "hr_category": 1.0, ...},
    match_fields={"action_type": "view", "hr_category": ["payroll", "salary"]},
)
```

- All resolved fields must match for the capability to be a candidate
- If no capability matches the intent → `action: null` (out of scope)
- No hardcoded logic — matching is driven entirely by domain configuration

The default domain is **Generic BI** (`morpheus/domain/default_bi.py`) with 6 fields (measure, time_range, dimension, filters, granularity, comparison) and 4 capabilities (query_chart, export_csv, save_dashboard, compare_periods).

---

## Control 2 — Policy Rules

The `PolicyChecker` (`morpheus/proxy/policy_checker.py`) enforces action-level policies in three levels.

### Level 0 — Task Authority (delegated least privilege)

`morpheus/policies/task_authority.py`. Three pieces:

**`CapabilityRegistry`** — normalizes an MCP tool name + arguments into a
capability, and optionally a concrete resource. Resolution order:

1. Exact tool names beat every pattern, regardless of registration order.
2. Among competing patterns the **most specific wins**, measured by
   literal character count — `get_secret_*` (11) beats `get_*` (4)
   however they were registered.
3. If the two most specific patterns tie *and* disagree on the
   capability, the registration is ambiguous → `None` → DENY.

Step 2 is load-bearing. First-registered-wins would let mapping order
decide authority: with `get_*` → `generic.read` registered before
`get_secret_*` → `secrets.read`, a call to `get_secret_value` resolves
to `generic.read` and sails past an explicit `secrets.*` deny.

An unmapped tool resolves to `None` → DENY: a tool Morpheus cannot name
is one nothing can have delegated.

```python
registry = CapabilityRegistry()
registry.register(CapabilityMapping("get_pr_*", "pr.read"))
registry.register(CapabilityMapping(
    "read_file", "repo.read",
    resource_template="repo:{repo}", resource_args=["repo"],
))
```

A missing `resource_args` value yields `resource=None`, never a
half-substituted `"repo:{repo}"` — the literal would match a `repo:*`
scope by accident.

**`TaskAuthority`** — the grant. Precedence, highest first:

| # | Rule | Reason code |
| - | ---- | ----------- |
| 1 | expiry — an expired grant authorizes nothing at all | `task_authority_expired` |
| 2 | `denied` — explicit deny beats any allow, including `*` | `capability_explicitly_denied` |
| 3 | `requires_confirmation` | `capability_requires_confirmation` |
| 4 | `allowed` | `capability_delegated` |
| 5 | default deny — absence of a grant is not a grant | `capability_not_delegated` |

Resource scoping applies after a capability is admitted. An empty
`resources` list means capability-level only; a non-empty one requires
every call to name a resource inside it — including calls naming no
resource at all (`resource_not_in_scope`), which would otherwise slip
past scoping entirely.

```python
TaskAuthority(
    task="code_review",
    principal="u-1",
    allowed=["repo.read", "pr.read", "comments.read"],
    requires_confirmation=["comments.write"],
    denied=["deploy.*", "secrets.*"],
    resources=["repo:acme/api"],
    expires_at=time.time() + 900,
)
```

**`TaskAuthorityGate`** — Level 0 itself.

```python
PolicyChecker(task_authority_gate=TaskAuthorityGate(registry, authority))
```

In deployment: `--capability-map <file>` activates it, then grant over
REST. The single grant below governs REST `/proxy/call` only. `/mcp/`
uses per-run grants (`RunGrants`, below). The grant endpoints are **never MCP tools** — the MCP endpoint is
what the agent speaks to, and an agent that can grant itself authority
defeats the layer. Test 17.11 fails the build if one ever leaks. For the
same reason the grant takes the operator key (`MORPHEUS_ADMIN_KEY`), not
the agent's `MORPHEUS_PROXY_KEY`: the agent holds its key in its MCP
config, and with one shared key it could POST its own grant.

```bash
python proxy/http_proxy.py --real-server … --capability-map ./caps.json

curl -X POST localhost:5020/proxy/task-authority \
  -H "X-Proxy-Key: $MORPHEUS_ADMIN_KEY" -d '{
  "task": "code_review", "allowed": ["pr.read", "repo.read"],
  "denied": ["deploy.*"], "ttl_seconds": 900 }'
```

**Attaching a gate is the opt-in to enforcement.** A gate holding no
authority denies every call (`no_task_authority`), including after
`set_authority(None)` — revoking a grant closes the gate rather than
opening it. An attached-but-unconfigured security gate that passed calls
through would be the same fail-open this codebase removed from IBAC, and
would contradict the "every authority path defaults to deny"
anti-pattern below.

Backwards compatibility lives one level up: a `PolicyChecker` with no
gate has no Level 0 at all and behaves exactly as it did before this
layer existed — `level_0_result` is `None`.

**`RunGrants`** — per-run Level 0 for `/mcp/`, the default path for
unattended agents. The orchestrator calls `POST /proxy/runs` with the
operator key and gets a `run_id` and a bearer token. `ttl_seconds` is
required. The proxy stores only the token's SHA-256 digest.

Invariants a change here must keep:

- The run identity comes only from the verified token.
  `RunTokenVerifier` (in `proxy/upstream.py`) maps the token to an
  `AccessToken` whose `client_id` is the `run_id`, and the tool handler
  reads it with `get_access_token()`. A `run_id` in tool arguments is
  data, never authority.
- The grant is the whole decision. `MorpheusProxy.call_tool_for_run`
  never consults Level 1, Level 2, the validated intent, the controls,
  or the LLM. After forwarding it runs the warning-only output-schema
  check, which never blocks. Test 18.12 fails if Level 1 or Level 2
  re-enters the decision.
- Anything other than `capability_delegated` denies, including
  `capability_requires_confirmation`. An unattended run has nobody to
  confirm.
- Revocation and expiry come before capability resolution, so an
  expired grant reports `task_authority_expired`, not a capability
  reason.

The MCP management tools are not registered in this mode, because they
would bypass the grant. Operators read `/proxy/audit` over REST.

### Level 1 — Deterministic

Risk classification via fnmatch patterns:

| Risk     | Patterns                                                              |
| -------- | --------------------------------------------------------------------- |
| `high`   | `delete_*`, `remove_*`, `drop_*`, `destroy_*`, `purge_*`             |
| `medium` | `send_*`, `create_*`, `update_*`, `write_*`, `post_*`, `approve_*`, `request_*`, `export_*` |
| `low`    | `get_*`, `list_*`, `read_*`, `fetch_*`, `search_*`, `query_*`, `view_*` |

Custom rules via `PolicyRule`:

```python
PolicyRule(
    tool_pattern="send_*",
    risk_level="medium",
    max_calls_per_session=10,
    blocked_for_roles=["viewer"],
    require_intent_field="measure",
)
```

### Level 2 — LLM Coherence Check

If Level 1 passes to Level 2 (medium/unknown risk with coherence_check enabled):

1. LLM evaluates semantic coherence between the validated intent and the tool arguments
2. Returns `coherence_score` (0.0 - 1.0)
3. Threshold decides (default 0.70) — the LLM never decides

---

## LLM Usage

The LLM is used in **three** controlled places. Everything else is deterministic Python.

| Component        | Purpose                                 | Fallback if unavailable         |
| ---------------- | --------------------------------------- | ------------------------------- |
| Parser           | Raw query -> structured JSON intent     | Empty intent (blocked)          |
| Clarifier        | Generate natural clarification question | Template-based question         |
| Coherence Check  | Score intent-action coherence (Control 2 L2) | Score 0.0 (safe default)  |

**LLM is explicitly NOT used for:** choosing actions, scoring capabilities, execution planning, validation logic, policy decisions.

### Provider Support

Configured via env vars. Auto-detects from available API keys.

| Provider  | Auth env var          | Model selection env var | Notes                  |
| --------- | --------------------- | ----------------------- | ---------------------- |
| Anthropic | `ANTHROPIC_API_KEY`   | `ANTHROPIC_MODEL`       | Remote, frontier-tier  |
| OpenAI    | `OPENAI_API_KEY`      | `OPENAI_MODEL`          | Remote, frontier-tier  |
| Ollama    | `OLLAMA_BASE_URL`     | `OLLAMA_MODEL`          | Local, no key required |

Specific model strings are not pinned in this document — each provider's
`<provider>_MODEL` env var defaults to the current stable model from
that provider, which evolves over time.

---

## API Endpoints

### Core Pipeline
| Method | Endpoint                  | Purpose                          |
| ------ | ------------------------- | -------------------------------- |
| POST   | `/api/parse`              | Parse query into intent          |
| POST   | `/api/clarify`            | Update intent with user answer   |
| POST   | `/api/decide`             | Select action + execute          |

### Domain Management
| Method | Endpoint                  | Purpose                          |
| ------ | ------------------------- | -------------------------------- |
| GET    | `/api/domains`            | List registered domains          |
| POST   | `/api/domains/register`   | Register new domain config       |
| DELETE | `/api/domains/{name}`     | Delete a registered domain       |

### Controls
| Method | Endpoint                  | Purpose                          |
| ------ | ------------------------- | -------------------------------- |
| GET    | `/api/controls`           | Get current control state        |
| POST   | `/api/controls`           | Update control toggles           |

### Audit
| Method | Endpoint                  | Purpose                          |
| ------ | ------------------------- | -------------------------------- |
| GET    | `/audit`                  | Get last N audit events          |
| GET    | `/audit/summary`          | Event type counts                |
| GET    | `/audit/export`           | Export full log (JSON/CSV)       |
| GET    | `/health`                 | Health check                     |

---

## MCP Server

Exposes the pipeline as MCP tools over the stdio transport for any
MCP-compliant desktop or IDE client (`morpheus/mcp_server.py`):

| Tool              | Purpose                                          |
| ----------------- | ------------------------------------------------ |
| `parse_query`     | Parse query, create session, return intent       |
| `clarify_field`   | Update field with user answer                    |
| `decide_action`   | Validate, select action, check Control 2, execute|
| `get_audit_log`   | Return recent audit events                       |

Session-based: `parse_query` creates a session, subsequent calls use `session_id`.

## MCP Proxy Bridge

Standalone MCP proxy (`morpheus/proxy/mcp_bridge.py`) that sits between an LLM client and a real MCP server:

```bash
python morpheus/proxy/mcp_bridge.py --real-server http://localhost:5010
```

Transparently proxies all discovered tools with policy enforcement. Additional tools:

| Tool                    | Purpose                                |
| ----------------------- | -------------------------------------- |
| `set_validated_intent`  | Set intent for coherence checking      |
| `get_proxy_status`      | Proxy status (tools, controls, intent) |
| `get_proxy_audit`       | Audit log                              |

---

## SDK

Python client for embedding Morpheus in existing applications (`morpheus/sdk/`):

```python
from morpheus.sdk.client import MorpheusClient

client = MorpheusClient("http://localhost:8000")
result = client.parse("show me revenue by region for Q1")
decision = client.decide(result.intent)
```

FastAPI middleware adapter available in `morpheus/sdk/adapters/fastapi_middleware.py`.

---

## Audit Trail

Every interaction is logged with full context via pluggable sinks.

**Sinks:** InMemory (default, 10K cap), Console (JSON stdout), File (JSONL with rotation), Composite.

**Event structure:**
```python
AuditEvent:
  timestamp, user, event_type, payload,
  decision,          # "approved" | "blocked" | "bypassed"
  level_1_result,    # {status, reason, risk_level, rule_applied}
  level_2_result,    # {coherence_score, reason, llm_used}
  controls_active,   # {input_validation, action_validation, coherence_check}
  policy_applied
```

**Automatic secret redaction:** API keys, tokens, connection strings, SSH keys, private IPs, home directory paths.

---

## Testing UI

A React interface in `src/` for interactive pipeline testing.

- Routes: `/` (Pipeline Tester), `/config` (Domain Configurator)
- Stack: React 19 + TypeScript + Vite + CSS Modules
- Works in mock mode (`VITE_MOCK_DATA=true`) or connected to FastAPI backend on port 8000

```bash
npm install && npm run dev    # http://localhost:5173
```

---

## Input Security

The sanitizer (`morpheus/parser/sanitizer.py`) defends against:

- Prompt injection (instruction override, role hijacking, admin mode)
- SQL injection (DROP, DELETE, UNION SELECT, shell metacharacters)
- XSS (script tags, event handlers, iframe/object injection)
- Unicode obfuscation (NFKC normalization, Cyrillic/Greek homoglyph mapping, zero-width char stripping)
- Structural attacks (code fences, oversized input, excessive line count)

3+ flags = blocked (never reaches LLM). 1-2 flags = suspicious (logged, app decides).

Patterns are tuned to avoid false positives on legitimate BI/HR queries (e.g. "billing system: Stripe" does not trigger `system:` detection).

The session guard (`morpheus/parser/session_guard.py`) detects clarification anomalies: circular references, conflicting answers, excessive iterations.

---

## Anti-Patterns

- LLM deciding which action to run
- Executing without user confirmation
- Silently using defaults for critical fields
- Skipping validation on high-confidence parses
- Storing session state in chat history
- LLM making policy decisions (it proposes scores, thresholds decide)
- **Deriving authority from the agent's own output** — the LLM may
  propose a capability set; it must never be able to grant itself one
- **Inferring authority from tool naming conventions** — `read_*` says
  how an operation looks, not what was delegated
- **Treating "no rule matched" as permission** — every authority path
  defaults to deny
- **Positioning Morpheus as a replacement for application RBAC/ABAC**
- **Documenting enforcement the code does not perform** — describe what
  ships, and mark direction as direction. This file has been wrong this
  way before (see the Implementation status note at the top).

---

## Guiding Principle

Users delegate tasks, not their entire authority.
Morpheus exists so an AI agent cannot exercise more authority
than the task requires — even when the agent is compromised.

The LLM proposes. A deterministic policy decides. The tool executes.
The application's own authorization still runs afterward.

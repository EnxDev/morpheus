# Morpheus Architecture

## System Overview

Morpheus is a deterministic control layer with two independent controls:

```
User Input
  |
  v
[Control 1: Input Validation]
  Sanitizer -> Parser -> Validator -> Confidence Check -> Clarifier -> Session Guard -> Decision Engine
  (Sanitizer blocks suspicious input. Validator + Confidence Check are
  descriptive at /api/parse — both surface their verdicts in the response
  but neither short-circuits the pipeline at this gate. The actual
  blocking happens later: at /api/decide for missing fields, and at the
  proxy hop for tool-call dispatch via Control 2.)
  |
  v
[Control 2: Action Validation]
  MCP Proxy -> Risk Classification (name + description) -> Coherence Check (D1 sanitize → D2 schema → D3 LLM) -> Forward/Block
  ^ ^
  | |
  | +- REST   ingress: POST /proxy/call (proprietary endpoints)
  +--- MCP    ingress: /mcp/ streamable-HTTP (spec-compliant endpoint, MCP clients)
  |
  v
Real MCP Tool Server   (downstream transport: plain_jsonrpc | streamable_http)
```

## Pipeline Sequence

```mermaid
sequenceDiagram
    actor User
    participant FE as Frontend
    participant API as FastAPI
    participant Parser as Parser
    participant Validator as Validator
    participant Policy as Confidence Policy
    participant Clarifier as Clarifier
    participant Decision as Decision Engine
    participant Proxy as MCP Proxy
    participant Real as Real MCP Server
    participant Ollama as LLM Provider

    User->>FE: Submit query
    FE->>API: POST /api/parse {query}

    Note over API: Check Control 1 toggle

    alt Control 1 enabled
        API->>Parser: parse(query)
        Parser->>Ollama: POST /api/generate
        Ollama-->>Parser: JSON intent
        API->>Validator: validate(intent)
        API->>Policy: check(intent)
        API-->>FE: {intent, low_confidence, valid}
    else Control 1 disabled
        API-->>FE: {intent, decision: "bypassed"}
    end

    FE-->>User: Show intent + confidence bars

    alt Low confidence fields exist
        loop Max 3 iterations
            FE-->>User: Clarification question
            User->>FE: Answer
            FE->>API: POST /api/clarify
        end
    end

    User->>FE: Confirm intent
    FE->>API: POST /api/decide {intent}

    Note over API: Check Control 2 toggle

    API->>Decision: select_action(intent)
    Decision-->>API: {action, score}
    API->>Proxy: call_tool(tool_name, params, intent)

    alt Control 2 enabled
        Proxy->>Proxy: classify_risk(tool_name)
        Proxy->>Proxy: check_coherence(params, intent)
        alt Approved
            Proxy->>Real: Forward call
            Real-->>Proxy: Result
        else Blocked
            Proxy-->>API: Blocked + reason
        end
    else Control 2 disabled
        Proxy->>Real: Forward (bypassed)
        Real-->>Proxy: Result
    end

    API-->>FE: {action, score, audit_log}
```

## Component Architecture

```mermaid
graph LR
    subgraph LLM["LLM Calls (via provider abstraction)"]
        P[Parser] -->|extract intent| LP[LLM Provider]
        V[Validator] -->|YES/NO check| LP
        C[Clarifier] -->|gen question| LP
        CC2[L2 Coherence Check] -->|score coherence| LP
        LP -->|ollama / openai / anthropic provider| O[LLM Backend]
    end

    subgraph Deterministic["No LLM (pure Python)"]
        CP[Confidence Policy]
        DE[Decision Engine]
        PB[Plan Builder]
        EE[Execution Engine]
        AU[Audit Logger]
        PC[Policy Checker]
        RC[Risk Classifier]
        CC[Parser Coherence Check]
    end

    subgraph Proxy["MCP Proxy"]
        TD[Tool Discovery]
        PS[Proxy Server]
    end

    style LLM fill:#2d1b4e,stroke:#4a2d6e,color:#e8e8e8
    style Deterministic fill:#0d2b1b,stroke:#1b3b2b,color:#e8e8e8
    style Proxy fill:#1b2d0d,stroke:#2b3b1b,color:#e8e8e8
```

## Two Independent Controls

| State | Behavior |
|-------|----------|
| Both on | Full validation pipeline |
| Control 1 off | Skips input validation, logs as "bypassed" |
| Control 2 off | Skips action validation, forwards all calls, logs as "bypassed" |
| Both off | No validation, everything logged as "bypassed" |

"Bypassed" is not an error — it is a deliberate, traceable decision.

## Risk Classification

Hybrid classification using three signals in priority order:

```
1. Tool Name -> fnmatch against patterns -> Risk Level (highest priority)

  delete_*, remove_*, drop_*, destroy_*, purge_*                              -> HIGH   (blocked, requires confirmation)
  send_*, create_*, update_*, write_*, post_*, approve_*, request_*, export_* -> MEDIUM (coherence check required)
  get_*, list_*, read_*, fetch_*, search_*, query_*, view_*                   -> LOW    (auto-approved)

2. Tool Description -> keyword regex (if name didn't match)

  "permanently", "irreversible", "destructive", "cannot be undone"  -> HIGH
  "create", "modify", "publish", "send", "deploy"                   -> MEDIUM
  "read-only", "retrieve", "idempotent", "no side effects"          -> LOW

3. No match on name or description                                  -> UNKNOWN (coherence check + confirmation)
```

Name patterns always take priority. A `get_data` tool with a destructive
description is still classified as LOW because the name pattern matches first.

## Audit Trail

Every event includes:
- `timestamp` (ISO 8601)
- `user` (default "system")
- `event_type` (e.g., "tool_call_intercepted", "policy_decision")
- `decision` ("approved" | "blocked" | "bypassed")
- `controls_active` (which controls were enabled)
- `policy_applied` (which policy matched)
- `payload` (event-specific data)

Pluggable sinks: InMemory, Console, File (JSONL with rotation).

## File Map

```
morpheus/
  __init__.py            # Package shim — exposes morpheus.X import paths
  main.py                # FastAPI app + endpoints
  controls.py            # Control 1 & 2 & coherence toggles
  audit/
    logger.py            # Enhanced audit with sinks + secret redaction
  parser/
    parser.py            # LLM-based intent parser
    sanitizer.py         # Input sanitization (injection, SQL, XSS, Unicode)
    coherence.py         # Parser output coherence check
    session_guard.py     # Cross-iteration anomaly detection
  validator/
    validator.py         # Two-phase validation
  clarifier/
    clarifier.py         # Answer validation + LLM question generation
  policies/
    confidence_policy.py # Per-field threshold + ambiguity detection
    ibac.py              # Intent-Based Access Control (authorization tuples)
  decision_engine/
    engine.py            # Deterministic action selection
  execution/
    plan.py              # Plan builder
    engine.py            # Plan executor with retry
    review.py            # Plan review (structural + constraint checks)
  domain/
    config.py            # Domain configuration + IBAC tuple templates
    registry.py          # Domain registry
    default_bi.py        # Default BI domain config
  proxy/
    discovery.py         # Dynamic tool discovery
    policy_checker.py    # Risk + coherence + policy (L1 + L2)
    proxy_server.py      # MCP proxy server
    transport.py         # Downstream transports: plain_jsonrpc + streamable_http
    upstream.py          # Upstream MCP streamable-HTTP server endpoint (/mcp/)
    mcp_bridge.py        # Standalone MCP proxy bridge (stdio transport)
    http_proxy.py        # HTTP proxy service (REST + /mcp/ on one FastAPI app)
  llm/
    provider.py          # Abstract LLM provider + auto-detection
    openai.py            # OpenAI provider (env: OPENAI_API_KEY)
    ollama.py            # Ollama provider (local, no key required)
    anthropic.py         # Anthropic provider (env: ANTHROPIC_API_KEY)
  sdk/
    client.py            # HTTP client
    types.py             # Pydantic models
    adapters/
      fastapi_middleware.py  # ASGI middleware
  mcp_server.py          # MCP tools (stdio transport for desktop/IDE clients)
  tests/
    run_all_tests.py     # Full test suite (351 tests, 18 layers)
    test_cases.py        # E2E mock tests
    mock_mcp_server.py   # Mock MCP server for proxy testing
```

## IBAC — Intent-Based Access Control

The validated intent generates **authorization tuples** that constrain every execution step.

```
Intent validated → IntentPolicyMapper → AuthorizationTuples
  → Each plan step checked: does it have a matching tuple?
  → Step authorized → execute
  → No matching tuple → BLOCKED

Example:
  Intent: {action_type: "view", hr_category: "payroll", data_subject: "self"}
  Tuples: [read:payroll:self, read:employee:self]

  Step "fetch_payroll_data" (requires: read:payroll) → matches read:payroll:self → ✓
  Step "send_to_ceo" (requires: write:email) → NO MATCH → BLOCKED
```

**Sensitive resources** require exact tuple match — wildcards are blocked:

```
Tuple: read:payroll:*
  → payroll:self       → ✓ (not sensitive)
  → payroll:ceo        → ✗ (sensitive, wildcard blocked)
  → payroll:ceo (exact tuple) → ✓ (exact always works)
```

The `TupleEvaluator` is a Protocol — replaceable with Cedar, OPA, or OpenFGA:

```python
class TupleEvaluator(Protocol):
    def evaluate(self, tuples: list[AuthorizationTuple], step: dict) -> EvaluationResult: ...
```

## Plan Review

Validates execution plans before they run:

| Check | What it catches |
|-------|----------------|
| Empty plan | No steps to execute |
| Step ordering (pure → reversible → side_effect) | Irreversible action before verification |
| Max total timeout | Plan would run too long |
| Max side-effect steps | Too many irreversible operations |
| Max retries per step | Retry storms |
| IBAC tuple enforcement | Step accessing unauthorized resources |

"""Morpheus HTTP Proxy — exposes the MCP proxy as an HTTP service.

Allows any HTTP client (demo apps, LangChain, n8n, Superset, etc.)
to route tool calls through Morpheus Control 2 without MCP stdio.

Endpoints:
    POST   /proxy/call            — call a tool through the proxy (REST, Control 2)
    GET    /proxy/tools           — list discovered tools
    GET    /proxy/status          — proxy health + tool count
    POST   /proxy/intent          — set the validated intent for coherence checks
    POST   /proxy/task-authority  — grant Level 0 authority for REST /proxy/call
    POST   /proxy/runs            — issue a per-run grant and its /mcp/ bearer token
    GET    /proxy/runs            — list run grants (never their tokens)
    DELETE /proxy/runs/{run_id}   — revoke a run
    GET    /proxy/audit           — audit trail
    /mcp/                         — native MCP; with --capability-map, needs a run token

Run:
    cd morpheus
    python proxy/http_proxy.py --real-server http://localhost:5010 --port 5020

    # With API key (recommended):
    MORPHEUS_PROXY_KEY=my-secret python proxy/http_proxy.py --real-server http://localhost:5010

    # Against a streamable-HTTP MCP server (e.g. FastMCP, Superset MCP):
    python proxy/http_proxy.py --real-server http://localhost:5008/mcp --transport streamable_http

    # Or via env var (same effect as --transport):
    MORPHEUS_DOWNSTREAM_TRANSPORT=streamable_http python proxy/http_proxy.py --real-server http://localhost:5008/mcp
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dotenv import load_dotenv
load_dotenv(Path(__file__).resolve().parent.parent / ".env")

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
import uvicorn

from audit.logger import AuditLogger
from controls import ControlManager
from policies.task_authority import (
    CapabilityRegistry,
    RunGrants,
    TaskAuthority,
    TaskAuthorityGate,
)
from proxy.proxy_server import MorpheusProxy
from proxy.policy_checker import PolicyChecker
from proxy.transport import (
    DownstreamTransport,
    PlainJsonRpcTransport,
    StreamableHttpTransport,
    TRANSPORT_PLAIN_JSONRPC,
    TRANSPORT_STREAMABLE_HTTP,
    VALID_TRANSPORTS,
)
from proxy.upstream import ProxyKeyAuthMiddleware, UpstreamMcp


# ── Config ───────────────────────────────────────────────────────────────────

PROXY_API_KEY = os.environ.get("MORPHEUS_PROXY_KEY", "")
# Operator-only: the agent holds PROXY_API_KEY, so it must not also hold the
# key that rewrites its grant, its intent, or its controls.
PROXY_ADMIN_KEY = os.environ.get("MORPHEUS_ADMIN_KEY", "")
MAX_RESPONSE_CHARS = 100_000


# ── State ────────────────────────────────────────────────────────────────────

_proxy: MorpheusProxy | None = None
_control_manager: ControlManager | None = None
_validated_intent: dict | None = None
_upstream_mcp: UpstreamMcp | None = None
_task_authority_gate: TaskAuthorityGate | None = None
_run_grants: RunGrants | None = None


def _get_validated_intent() -> dict | None:
    """Read the module-level intent global. Used by UpstreamMcp's tools."""
    return _validated_intent


def _set_validated_intent(intent: dict) -> None:
    """Write the module-level intent global. Used by the MCP admin tool."""
    global _validated_intent
    _validated_intent = intent


# ── Request/Response models ──────────────────────────────────────────────────

class ToolCallRequest(BaseModel):
    tool: str
    params: dict = Field(default_factory=dict)
    intent: dict | None = None          # validated intent for coherence check
    controls_active: dict | None = None  # override control state

class IntentSetRequest(BaseModel):
    intent: dict

class TaskAuthorityRequest(BaseModel):
    """A task-authority grant. Mirrors ``TaskAuthority.from_dict``."""

    task: str
    principal: str = "system"
    allowed: list[str] = Field(default_factory=list)
    requires_confirmation: list[str] = Field(default_factory=list)
    denied: list[str] = Field(default_factory=list)
    resources: list[str] = Field(default_factory=list)
    scopes: dict[str, list[str]] = Field(default_factory=dict)
    ttl_seconds: float | None = None

class RunGrantRequest(TaskAuthorityRequest):
    """A per-run grant. Unlike a task grant it must expire."""

    ttl_seconds: float = Field(gt=0)

class ToolCallResponse(BaseModel):
    status: str  # approved, blocked, bypassed, error
    result: dict | None = None
    decision: dict | None = None
    tool: str = ""


# ── App ──────────────────────────────────────────────────────────────────────

app = FastAPI(title="Morpheus HTTP Proxy")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # Proxy is internal — restrict in production
    allow_credentials=False,
    allow_methods=["GET", "POST", "DELETE"],  # DELETE: /proxy/task-authority revoke
    allow_headers=["Content-Type", "Authorization", "X-Proxy-Key"],
)


# ── Auth middleware ──────────────────────────────────────────────────────────

def _presented_key(request: Request) -> str:
    return request.headers.get("X-Proxy-Key") or request.headers.get("Authorization", "").removeprefix("Bearer ")


def _check_auth(request: Request) -> None:
    """Validate API key if configured. The operator key outranks the agent's, so it passes too."""
    if not PROXY_API_KEY:
        return  # No key configured — open access (dev mode)
    key = _presented_key(request)
    if key != PROXY_API_KEY and not (PROXY_ADMIN_KEY and key == PROXY_ADMIN_KEY):
        raise HTTPException(status_code=401, detail="Invalid or missing proxy API key")


def _check_admin_auth(request: Request) -> None:
    """Gate the operator control plane. Open only when no key is configured at all."""
    if not PROXY_API_KEY and not PROXY_ADMIN_KEY:
        return  # dev mode, as the startup banner advertises
    if not PROXY_ADMIN_KEY:
        # Fail closed: the agent's key must never double as the operator's.
        raise HTTPException(
            status_code=403,
            detail="Control plane disabled: set MORPHEUS_ADMIN_KEY to enable it",
        )
    if _presented_key(request) != PROXY_ADMIN_KEY:
        raise HTTPException(status_code=401, detail="Invalid or missing admin key")


# ── Endpoints ────────────────────────────────────────────────────────────────

@app.post("/proxy/call", response_model=ToolCallResponse)
async def proxy_call(req: ToolCallRequest, request: Request):
    """Call a tool through the Morpheus proxy.

    The proxy checks, in order:
    0. Task authority (L0 — deterministic) if a TaskAuthorityGate is
       attached to the PolicyChecker. Absent a gate, L0 does not run.
    1. Risk classification (L1 — deterministic)
    2. Coherence with validated intent (L2 — optional LLM)

    Then forwards to the real MCP server or blocks.

    NOTE: IBAC authorization tuples are NOT evaluated on this path.
    They run in the Control 1 pipeline (`main.py` /api/decide) against
    execution-plan steps. The delegated-authority check at this hop is
    Level 0 above.
    """
    _check_auth(request)
    if req.controls_active is not None:
        _check_admin_auth(request)

    if _proxy is None:
        raise HTTPException(status_code=503, detail="Proxy not initialized")

    # Use request intent, stored intent, or none
    intent = req.intent or _validated_intent
    controls = req.controls_active
    if controls is None and _control_manager:
        controls = _control_manager.get_controls().to_dict()

    result = _proxy.call_tool(
        tool_name=req.tool,
        arguments=req.params,
        original_intent=intent,
        controls_active=controls,
    )

    # Truncate oversized responses
    if result.get("status") in ("approved", "bypassed") and result.get("result"):
        content = result["result"]
        if isinstance(content, dict):
            text_items = content.get("content", [])
            for item in text_items:
                if isinstance(item, dict) and "text" in item:
                    text = item["text"]
                    if len(text) > MAX_RESPONSE_CHARS:
                        item["text"] = text[:MAX_RESPONSE_CHARS] + "\n[TRUNCATED]"
                        _proxy.logger.log("response_truncated", {
                            "tool": req.tool,
                            "original_chars": len(text),
                        })

    return ToolCallResponse(
        status=result.get("status", "error"),
        result=result.get("result"),
        decision=result.get("decision"),
        tool=req.tool,
    )


@app.get("/proxy/tools")
async def proxy_tools(request: Request):
    """List all discovered tools from the real MCP server."""
    _check_auth(request)
    if _proxy is None:
        raise HTTPException(status_code=503, detail="Proxy not initialized")
    return {
        "tools": _proxy.get_proxied_tools(),
        "count": _proxy.tool_count,
    }


@app.get("/proxy/status")
async def proxy_status(request: Request):
    """Proxy health check."""
    _check_auth(request)
    controls = _control_manager.get_controls().to_dict() if _control_manager else {}
    return {
        "status": "ok",
        "real_server": _proxy.real_server_url if _proxy else None,
        "tool_count": _proxy.tool_count if _proxy else 0,
        "controls": controls,
        "intent_set": _validated_intent is not None,
    }


@app.post("/proxy/intent")
async def proxy_set_intent(req: IntentSetRequest, request: Request):
    """Set the validated intent for coherence checks.

    Call this after Control 1 has validated the user's intent,
    before calling /proxy/call.
    """
    _check_admin_auth(request)
    global _validated_intent
    _validated_intent = req.intent
    _proxy.logger.log("proxy_intent_set", {"intent_fields": list(req.intent.keys())})
    return {"status": "ok", "fields": list(req.intent.keys())}


# ── Task authority (Control 2 Level 0) ───────────────────────────────────────
#
# DELIBERATELY REST-ONLY. These endpoints are never registered as MCP
# tools, because the MCP endpoint is the surface the *agent* speaks to.
# An agent able to call `grant_task_authority` could widen its own
# authority the moment it was compromised, which is the whole failure
# this layer exists to prevent. The grant must arrive out-of-band, from
# whatever component actually knows what the user delegated.
#
# See upstream.py's _register_admin_tools for the MCP-side tools and the
# reasoning about which of those are safe to expose.

@app.post("/proxy/task-authority")
async def proxy_set_task_authority(req: TaskAuthorityRequest, request: Request):
    """Grant task authority for the current task. Replaces any prior grant."""
    _check_admin_auth(request)
    if _task_authority_gate is None:
        raise HTTPException(
            status_code=409,
            detail=(
                "No capability map configured — Level 0 is not active. "
                "Start the proxy with --capability-map to enable "
                "task-authority enforcement."
            ),
        )
    authority = TaskAuthority.from_dict(req.model_dump())
    _task_authority_gate.set_authority(authority)
    _proxy.logger.log("task_authority_granted", authority.to_dict())
    return {"status": "ok", "authority": authority.to_dict()}


@app.delete("/proxy/task-authority")
async def proxy_revoke_task_authority(request: Request):
    """Revoke the active grant. The gate closes — every call now denies."""
    _check_admin_auth(request)
    if _task_authority_gate is None:
        raise HTTPException(status_code=409, detail="Level 0 is not active")
    _task_authority_gate.set_authority(None)
    _proxy.logger.log("task_authority_revoked", {})
    return {"status": "ok", "authority": None}


@app.get("/proxy/task-authority")
async def proxy_get_task_authority(request: Request):
    """Inspect the active grant, or null if none/Level 0 inactive."""
    _check_auth(request)
    if _task_authority_gate is None:
        return {"level_0_active": False, "authority": None}
    authority = _task_authority_gate.authority
    return {
        "level_0_active": True,
        "capabilities": _task_authority_gate.registry.capabilities,
        "authority": authority.to_dict() if authority else None,
    }


# ── Per-run grants (the /mcp/ authority) ─────────────────────────────────────
#
# REST-only and operator-keyed for the same reason as task authority: a
# run must never be able to mint or widen its own grant.

def _require_run_grants() -> RunGrants:
    if _run_grants is None:
        raise HTTPException(
            status_code=409,
            detail=(
                "Run grants are not active. Start the proxy with "
                "--capability-map to enable per-run grants on /mcp/."
            ),
        )
    return _run_grants


@app.post("/proxy/runs", status_code=201)
async def proxy_issue_run(req: RunGrantRequest, request: Request):
    """Issue one run's grant. The token is returned here and never again."""
    _check_admin_auth(request)
    grants = _require_run_grants()
    try:
        grant, token = grants.issue(req.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    _proxy.logger.log("run_grant_issued", grant.to_dict())
    return {
        "run_id": grant.run_id,
        "token": token,
        "expires_at": grant.authority.expires_at,
        "grant": grant.to_dict(),
    }


@app.get("/proxy/runs")
async def proxy_list_runs(request: Request):
    _check_admin_auth(request)
    return {"runs": [g.to_dict() for g in _require_run_grants().list()]}


@app.delete("/proxy/runs/{run_id}")
async def proxy_revoke_run(run_id: str, request: Request):
    """Revoke a run. Idempotent; its calls now deny with run_grant_revoked."""
    _check_admin_auth(request)
    grant = _require_run_grants().revoke(run_id)
    if grant is None:
        raise HTTPException(status_code=404, detail=f"Unknown run {run_id!r}")
    _proxy.logger.log("run_grant_revoked", grant.to_dict())
    return {"status": "ok", "grant": grant.to_dict()}


@app.get("/proxy/audit")
async def proxy_audit(request: Request, last_n: int = 50):
    """Get proxy audit log."""
    _check_auth(request)
    if _proxy is None:
        return {"events": [], "summary": {}}
    return {
        "events": _proxy.logger.last(last_n),
        "summary": _proxy.logger.summary(),
    }


# ── Startup ──────────────────────────────────────────────────────────────────

def _build_transport(real_server_url: str, transport_name: str) -> DownstreamTransport:
    """Construct the chosen downstream transport. Fails loud on unknown name.

    The validity check here is a belt-and-braces guard: argparse's
    ``choices=`` already rejects bad CLI values, but env-var values bypass
    that path, so we validate again before instantiation.
    """
    if transport_name not in VALID_TRANSPORTS:
        raise ValueError(
            f"Unknown downstream transport {transport_name!r}. "
            f"Valid values: {sorted(VALID_TRANSPORTS)}"
        )
    if transport_name == TRANSPORT_STREAMABLE_HTTP:
        return StreamableHttpTransport(real_server_url)
    return PlainJsonRpcTransport(real_server_url)


def load_capability_map(path: str) -> CapabilityRegistry:
    """Load the tool→capability map that Level 0 resolves against.

    Accepts either a bare JSON list of entries or an object with a
    ``capabilities`` key. Malformed entries raise — see
    ``CapabilityRegistry.from_config`` for why this fails loudly at
    startup rather than degrading into deny-everything at runtime.
    """
    with open(path, "r", encoding="utf-8") as fh:
        data = json.load(fh)
    entries = data.get("capabilities", []) if isinstance(data, dict) else data
    if not isinstance(entries, list):
        raise ValueError(
            f"{path}: expected a JSON list of capability entries, or an "
            f"object with a 'capabilities' list"
        )
    return CapabilityRegistry.from_config(entries)


def init_proxy(
    real_server_url: str,
    transport_name: str = TRANSPORT_PLAIN_JSONRPC,
    *,
    mcp_path: str = "/mcp/",
    mcp_stateless: bool = False,
    expose_admin_mcp_tools: bool = True,
    capability_map_path: str = "",
    allow_mcp_intent_write: bool = False,
) -> None:
    """Initialize the proxy connection to the real MCP server.

    Also stands up the upstream MCP streamable-HTTP endpoint at
    ``mcp_path`` (mounted on the same FastAPI app) and threads its
    lifespan context onto the parent app's router. See
    ``docs/streamable-http-upstream.md`` §8 for why the lifespan
    threading is mandatory — without it the first MCP request fails
    with "Task group is not initialized".
    """
    global _proxy, _control_manager, _upstream_mcp, _task_authority_gate, _run_grants

    logger = AuditLogger()
    _control_manager = ControlManager(logger=logger)

    transport = _build_transport(real_server_url, transport_name)
    logger.log("downstream_transport_selected", {
        "transport": transport.name,
        "server_url": real_server_url,
    })

    # ── Control 2 Level 0 and per-run grants ─────────────────────────
    # Only active when the operator supplies a capability map. Without
    # one there is no way to name what a tool does, so there is nothing
    # a grant could refer to — both stay absent and behavior is
    # unchanged. With one, both start empty and deny: the gate governs
    # REST /proxy/call until POST /proxy/task-authority, and /mcp/
    # admits only run tokens from POST /proxy/runs.
    _task_authority_gate = None
    _run_grants = None
    if capability_map_path:
        registry = load_capability_map(capability_map_path)
        _task_authority_gate = TaskAuthorityGate(registry)
        _run_grants = RunGrants(registry)
        logger.log("task_authority_enabled", {
            "capability_map": capability_map_path,
            "capabilities": registry.capabilities,
        })

    _proxy = MorpheusProxy(
        real_server_or_transport=transport,
        policy_checker=PolicyChecker(task_authority_gate=_task_authority_gate),
        logger=logger,
        run_grants=_run_grants,
    )

    # ── Upstream MCP endpoint ────────────────────────────────────────
    # Build the upstream module after _proxy exists. It captures
    # intent_provider / intent_setter as closures over the module-level
    # globals so live updates from REST `/proxy/intent` and from the
    # `set_validated_intent` MCP tool stay coherent.
    _upstream_mcp = UpstreamMcp(
        _proxy,
        expose_admin_tools=expose_admin_mcp_tools,
        stateless=mcp_stateless,
        mount_path=mcp_path,
        control_manager=_control_manager,
        intent_provider=_get_validated_intent,
        intent_setter=_set_validated_intent,
        allow_intent_write=allow_mcp_intent_write,
    )

    # ── Lifespan wiring (THE FOOTGUN — see design doc §8) ────────────
    # FastAPI does NOT propagate a sub-app's lifespan automatically.
    # We must thread FastMCP's StreamableHTTPSessionManager.run() through
    # the parent app's lifespan or the first /mcp/ request fails with
    # "Task group is not initialized" (start-time looks fine; failure
    # only at request time).
    upstream = _upstream_mcp
    @contextlib.asynccontextmanager
    async def _mcp_lifespan(parent_app):
        async with upstream.lifespan_context(parent_app):
            yield
    app.router.lifespan_context = _mcp_lifespan

    # ── Mount the MCP sub-app ────────────────────────────────────────
    # Run mode: FastMCP's run-token verifier is the only auth, so the
    # shared MORPHEUS_PROXY_KEY is NOT accepted on /mcp/. Otherwise the
    # proxy-key middleware guards /mcp/ exactly as _check_auth guards REST.
    if _upstream_mcp.run_mode:
        app.mount(mcp_path, _upstream_mcp.asgi_app)
    else:
        app.mount(mcp_path, ProxyKeyAuthMiddleware(_upstream_mcp.asgi_app, PROXY_API_KEY))


# ── CLI ──────────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(description="Morpheus HTTP Proxy")
    parser.add_argument(
        "--real-server",
        default=os.environ.get("MORPHEUS_REAL_SERVER", "http://localhost:5010"),
        help="URL of the real MCP server to proxy",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=int(os.environ.get("MORPHEUS_PROXY_PORT", "5020")),
        help="Port for the HTTP proxy (default: 5020)",
    )
    parser.add_argument(
        "--transport",
        default=os.environ.get("MORPHEUS_DOWNSTREAM_TRANSPORT", TRANSPORT_PLAIN_JSONRPC),
        choices=sorted(VALID_TRANSPORTS),
        help=(
            "Downstream MCP wire format. 'plain_jsonrpc' (default) is the "
            "original Morpheus JSON-RPC-over-HTTP dialect used by the demo "
            "servers. 'streamable_http' is the MCP spec's streamable-HTTP "
            "transport, required for servers like FastMCP-in-streamable mode."
        ),
    )
    parser.add_argument(
        "--mcp-path",
        default=os.environ.get("MORPHEUS_MCP_PATH", "/mcp/"),
        help="Path to mount the upstream MCP server endpoint (default: /mcp/)",
    )
    parser.add_argument(
        "--mcp-stateless",
        action="store_true",
        default=_truthy(os.environ.get("MORPHEUS_MCP_STATELESS", "")),
        help=(
            "Run the upstream MCP server in stateless mode (each POST is a "
            "fresh transport, no session tracking). Default: stateful."
        ),
    )
    parser.add_argument(
        "--no-admin-mcp-tools",
        action="store_true",
        default=_truthy(os.environ.get("MORPHEUS_NO_ADMIN_MCP_TOOLS", "")),
        help=(
            "Suppress the read-only management MCP tools "
            "(get_proxy_status, get_proxy_audit). Default: exposed, except "
            "with --capability-map, where no management tool is registered. "
            "set_validated_intent is gated separately by "
            "--allow-mcp-intent-write and is off by default."
        ),
    )
    parser.add_argument(
        "--capability-map",
        default=os.environ.get("MORPHEUS_CAPABILITY_MAP", ""),
        help=(
            "Path to a JSON tool→capability map. Supplying one activates "
            "per-run grants on /mcp/ (each run needs a token from "
            "POST /proxy/runs) and Level 0 task authority on REST "
            "/proxy/call (closed until POST /proxy/task-authority). "
            "Omit to run without either."
        ),
    )
    parser.add_argument(
        "--allow-mcp-intent-write",
        action="store_true",
        default=_truthy(os.environ.get("MORPHEUS_ALLOW_MCP_INTENT_WRITE", "")),
        help=(
            "Expose set_validated_intent as an MCP tool. OFF by default: "
            "it lets the agent rewrite the intent that Level 2 checks it "
            "against. REST POST /proxy/intent is unaffected."
        ),
    )
    args = parser.parse_args()

    if PROXY_API_KEY and PROXY_API_KEY == PROXY_ADMIN_KEY:
        print(
            "Configuration error: MORPHEUS_ADMIN_KEY must differ from "
            "MORPHEUS_PROXY_KEY, or the agent's key can rewrite its own grant",
            file=sys.stderr,
        )
        sys.exit(2)

    try:
        init_proxy(
            args.real_server,
            args.transport,
            mcp_path=args.mcp_path,
            mcp_stateless=args.mcp_stateless,
            expose_admin_mcp_tools=not args.no_admin_mcp_tools,
            capability_map_path=args.capability_map,
            allow_mcp_intent_write=args.allow_mcp_intent_write,
        )
    except (ValueError, OSError, json.JSONDecodeError) as exc:
        # Unknown transport via env var (argparse's choices= guards the
        # CLI path), or an unreadable/malformed capability map. Both are
        # startup-fatal on purpose — see load_capability_map.
        print(f"Configuration error: {exc}", file=sys.stderr)
        sys.exit(2)

    print(f"Morpheus HTTP Proxy starting...", file=sys.stderr)
    print(f"  Real server: {args.real_server}", file=sys.stderr)
    print(f"  Transport:   {args.transport}", file=sys.stderr)
    print(f"  Proxy port:  http://localhost:{args.port}", file=sys.stderr)
    print(f"  MCP path:    {args.mcp_path} ({'stateless' if args.mcp_stateless else 'stateful'})", file=sys.stderr)
    if _run_grants is not None:
        print("  Admin tools: none (run grants active)", file=sys.stderr)
        print(
            f"  Run grants:  ACTIVE ({args.capability_map}) — /mcp/ needs a "
            f"per-run token from POST /proxy/runs; the proxy key is not accepted there",
            file=sys.stderr,
        )
        print(
            "  Level 0:     ACTIVE — /proxy/task-authority governs REST "
            "/proxy/call only; CLOSED until granted",
            file=sys.stderr,
        )
    else:
        print(f"  Admin tools: {'suppressed' if args.no_admin_mcp_tools else 'exposed'}", file=sys.stderr)
        print("  Run grants:  inactive (no --capability-map)", file=sys.stderr)
        print("  Level 0:     inactive (no --capability-map)", file=sys.stderr)
    print(
        f"  MCP intent write: "
        f"{'ENABLED (agent can set intent)' if args.allow_mcp_intent_write else 'disabled'}",
        file=sys.stderr,
    )
    print(f"  Discovered:  {_proxy.tool_count} tools", file=sys.stderr)
    print(f"  Auth:        {'API key required' if PROXY_API_KEY else 'OPEN (set MORPHEUS_PROXY_KEY)'}", file=sys.stderr)

    uvicorn.run(app, host="0.0.0.0", port=args.port)


def _truthy(value: str) -> bool:
    """Standard truthy-string parser for env vars: 1 / true / yes (any case)."""
    return value.strip().lower() in ("1", "true", "yes", "on")


if __name__ == "__main__":
    main()

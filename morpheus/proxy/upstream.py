"""Upstream MCP streamable-HTTP endpoint for the Morpheus HTTP proxy.

This module owns everything that makes the proxy *look like* an MCP
server to client-facing connections. The companion module
``proxy/transport.py`` owns the inverse direction (the proxy speaking
streamable-HTTP downstream to a real MCP backend).

Architecture in one sentence: a :class:`UpstreamMcp` instance wraps a
:class:`MorpheusProxy`, exposes its tool catalogue via FastMCP, and
hands the FastAPI parent app a mountable ASGI sub-app plus the
lifespan context that sub-app needs.

Two modes, chosen by ``proxy.run_grants``. With run grants, each run
authenticates with its own bearer token and its grant alone decides
every call; no management tools are exposed. Without, the shared proxy
key guards the mount and Control 2 (L0/L1/L2) decides.

See ``docs/proxy/streamable-http-upstream.md`` for the full design — the
locked decisions in §4 are the contract this module follows.
"""

from __future__ import annotations

import functools
import json
from typing import TYPE_CHECKING, Any, Awaitable, Callable

import anyio.to_thread
from fastmcp import FastMCP
from fastmcp.server.auth import AccessToken
from fastmcp.server.auth.auth import TokenVerifier
from fastmcp.server.dependencies import get_access_token
from fastmcp.tools.base import ToolResult
from fastmcp.tools.tool import Tool
from mcp.types import ContentBlock, TextContent
from pydantic import PrivateAttr, TypeAdapter, ValidationError

if TYPE_CHECKING:
    from controls import ControlManager
    from policies.task_authority import RunGrants
    from proxy.proxy_server import MorpheusProxy


_DEFAULT_MOUNT_PATH = "/mcp/"
_EMPTY_SCHEMA = {"type": "object", "properties": {}}
_CONTENT_BLOCK = TypeAdapter(ContentBlock)


class RunTokenVerifier(TokenVerifier):
    """Admits a request only if its bearer token proves a known run.

    The AccessToken carries no ``expires_at``: grant expiry is a policy
    decision with a reason code, not a transport 401.
    """

    def __init__(self, run_grants: "RunGrants") -> None:
        super().__init__()
        self._run_grants = run_grants

    async def verify_token(self, token: str) -> AccessToken | None:
        run_id = self._run_grants.authenticate(token)
        if run_id is None:
            return None
        return AccessToken(token=token, client_id=run_id, scopes=[])


class _ProxiedTool(Tool):
    """A downstream tool advertised with its own inputSchema.

    FastMCP does not validate arguments for a Tool subclass; they reach
    ``run`` raw and the downstream validates them.
    """

    _dispatch: Callable[[str, dict], Awaitable[ToolResult]] = PrivateAttr()

    async def run(self, arguments: dict[str, Any]) -> ToolResult:
        return await self._dispatch(self.name, arguments)


class ProxyKeyAuthMiddleware:
    """ASGI middleware enforcing the same proxy-key check as the REST endpoints.

    Wraps an inner ASGI app. On each HTTP request:

    - ``proxy_key`` empty → pass through unchanged (parity with the
      REST dev-mode behaviour in :func:`http_proxy._check_auth`).
    - ``X-Proxy-Key: <key>`` matches → pass through.
    - ``Authorization: Bearer <key>`` matches → pass through.
    - Otherwise → respond 401 with a small JSON body, never reach the
      inner app.

    Scoped to the MCP mount; the existing ``_check_auth`` per-request
    helper continues to guard ``/proxy/*`` exactly as before.
    """

    def __init__(self, app, proxy_key: str) -> None:
        self._app = app
        self._proxy_key = proxy_key

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            # WebSocket / lifespan messages: pass straight through —
            # auth applies to HTTP requests only.
            await self._app(scope, receive, send)
            return

        if not self._proxy_key:
            # Dev mode: no key configured, accept everything.
            await self._app(scope, receive, send)
            return

        headers = {
            k.decode("latin-1").lower(): v.decode("latin-1")
            for k, v in scope.get("headers", [])
        }
        provided = headers.get("x-proxy-key")
        if provided is None:
            authz = headers.get("authorization", "")
            if authz.startswith("Bearer "):
                provided = authz[len("Bearer "):]

        if provided == self._proxy_key:
            await self._app(scope, receive, send)
            return

        body = b'{"error":"unauthorized"}'
        await send({
            "type": "http.response.start",
            "status": 401,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode("ascii")),
            ],
        })
        await send({"type": "http.response.body", "body": body})


def _extract_text(result: Any) -> str:
    """Flatten an MCP tool result to one string (used for error text)."""
    if isinstance(result, str):
        return result
    if isinstance(result, dict):
        content_list = result.get("content", [])
        if isinstance(content_list, list):
            texts = [c.get("text", "") for c in content_list if isinstance(c, dict)]
            if texts:
                return "\n".join(texts)
        if "structuredContent" in result:
            return json.dumps(result["structuredContent"])
        return json.dumps(result)
    return str(result)


def _content_blocks(result: Any) -> list[ContentBlock]:
    if not isinstance(result, dict):
        return [TextContent(type="text", text=_extract_text(result))]
    blocks = []
    for raw in result.get("content") or []:
        try:
            blocks.append(_CONTENT_BLOCK.validate_python(raw))
        except ValidationError:
            blocks.append(TextContent(type="text", text=json.dumps(raw, default=str)))
    return blocks


def _to_tool_result(envelope: dict) -> ToolResult:
    """Map the proxy's ``{status, decision, result}`` envelope to an MCP tool result.

    Denials and failures are tool errors (``isError``), never protocol
    errors, so the model can read why. ``meta.morpheus`` carries the
    machine-readable status and, on the run path, the reason code.
    """
    status = envelope["status"]
    decision = envelope.get("decision") or {}
    result = envelope.get("result")
    meta: dict[str, Any] = {"status": status}
    if "run_id" in decision:
        meta["reason"] = decision.get("reason")
        if decision["run_id"] is not None:
            meta["run_id"] = decision["run_id"]
    else:
        meta["policy_applied"] = decision.get("policy_applied")

    if status == "blocked":
        reason = meta.get("reason") or decision.get("reason") or "blocked by policy"
        return ToolResult(content=f"Denied by Morpheus: {reason}", is_error=True,
                          meta={"morpheus": meta})
    if status == "error":
        return ToolResult(content=_extract_text(result), is_error=True,
                          meta={"morpheus": meta})

    body = result if isinstance(result, dict) else {}
    structured = body.get("structuredContent")
    if not isinstance(structured, dict):
        structured = None
    is_error = bool(body.get("isError"))
    return ToolResult(content=_content_blocks(result), structured_content=structured,
                      is_error=is_error, meta={"morpheus": meta})


class UpstreamMcp:
    """The MCP-server-side half of the proxy.

    Constructs a :class:`fastmcp.FastMCP` instance, registers each tool
    discovered by the wrapped :class:`MorpheusProxy`, optionally adds
    three management tools (``set_validated_intent``, ``get_proxy_status``,
    ``get_proxy_audit``), and subscribes to the proxy's
    tools-changed event so the FastMCP catalogue stays in sync.

    In run mode (``proxy.run_grants`` set) FastMCP authenticates every
    request with :class:`RunTokenVerifier` and no management tools are
    registered: they bypass the grant, and ``get_proxy_audit`` would
    show one run every other run's arguments.

    Construction does not start a server. The caller obtains the ASGI
    sub-app via :attr:`asgi_app` and the lifespan context via
    :meth:`lifespan_context`, mounts both onto a FastAPI app, and serves
    them with uvicorn — the integration point lives in
    :mod:`proxy.http_proxy`.
    """

    def __init__(
        self,
        proxy: "MorpheusProxy",
        *,
        expose_admin_tools: bool = True,
        stateless: bool = False,
        mount_path: str = _DEFAULT_MOUNT_PATH,
        control_manager: "ControlManager | None" = None,
        intent_provider: Callable[[], dict | None] | None = None,
        intent_setter: Callable[[dict], None] | None = None,
        allow_intent_write: bool = False,
    ) -> None:
        """Build the upstream MCP endpoint around a MorpheusProxy.

        ``control_manager`` is consulted on every proxied tool call to
        forward the operator's current control toggles to
        ``MorpheusProxy.call_tool``. When ``None`` (used in tests),
        the proxy's internal defaults apply.

        ``intent_provider`` returns the current validated intent — a
        zero-arg callable so the upstream module reads the value lazily
        each call rather than capturing a stale snapshot. In production
        this is wired to ``http_proxy._validated_intent`` via a small
        getter; in tests it can be a closure over a local dict.
        """
        self._proxy = proxy
        self._expose_admin_tools = expose_admin_tools
        self._stateless = stateless
        self._mount_path = mount_path
        self._control_manager = control_manager
        self._allow_intent_write = allow_intent_write
        self._intent_provider = intent_provider
        self._intent_setter = intent_setter

        run_grants = proxy.run_grants
        self._run_mode = run_grants is not None
        if self._run_mode:
            self._mcp: FastMCP = FastMCP(
                "Morpheus Proxy",
                instructions=(
                    "Morpheus MCP proxy. Every tools/call is decided by this "
                    "run's grant before anything reaches the downstream server."
                ),
                auth=RunTokenVerifier(run_grants),
            )
        else:
            self._mcp = FastMCP(
                "Morpheus Proxy",
                instructions=(
                    "Morpheus HTTP proxy MCP endpoint. Every tools/call is "
                    "validated by Control 2 (policy + coherence) before being "
                    "forwarded to the downstream MCP server."
                ),
            )

        # Track which proxied tool names are currently registered so
        # the tools-changed handler (Commit 6) can diff against the
        # latest get_proxied_tools() output. Admin tools are tracked
        # separately because they are static for the proxy's lifetime.
        self._registered_proxied_tools: set[str] = set()

        # The FastMCP-built Starlette ASGI sub-app. Lazily constructed
        # by ``asgi_app`` / ``lifespan_context`` so simple introspection
        # tests don't pay the http_app cost.
        self._asgi_app = None

        self._register_proxied_tools()
        if self._expose_admin_tools and not self._run_mode:
            self._register_admin_tools()

        # Subscribe to live discovery changes — when the downstream
        # announces tools/list_changed, the proxy fires this callback
        # and we re-sync the FastMCP catalogue (real body in Commit 6).
        self._proxy.add_tools_changed_listener(self._handle_tools_changed)

    # ── Tool registration ────────────────────────────────────────────

    def _register_proxied_tools(self) -> None:
        """Register every tool returned by ``proxy.get_proxied_tools``."""
        for tool_def in self._proxy.get_proxied_tools():
            self._register_one_proxied_tool(tool_def)

    def _register_one_proxied_tool(self, tool_def: dict) -> None:
        name = tool_def["name"]
        tool = _ProxiedTool(
            name=name,
            description=tool_def.get("description") or None,
            parameters=tool_def.get("inputSchema") or _EMPTY_SCHEMA,
        )
        tool._dispatch = self._dispatch
        self._mcp.add_tool(tool)
        self._registered_proxied_tools.add(name)

    async def _dispatch(self, tool_name: str, arguments: dict) -> ToolResult:
        """Route one call through the proxy off the event loop; the proxy does blocking HTTP.

        Controls and intent are read per call so an operator's change
        takes effect on the very next one.
        """
        if self._run_mode:
            token = get_access_token()
            call = functools.partial(
                self._proxy.call_tool_for_run,
                token.client_id if token else None, tool_name, arguments,
            )
        else:
            controls = None
            if self._control_manager is not None:
                controls = self._control_manager.get_controls().to_dict()
            intent = self._intent_provider() if self._intent_provider is not None else None
            call = functools.partial(
                self._proxy.call_tool,
                tool_name=tool_name,
                arguments=arguments,
                original_intent=intent,
                controls_active=controls,
            )
        return _to_tool_result(await anyio.to_thread.run_sync(call))

    def _register_admin_tools(self) -> None:
        """Register the three management tools.

        Mirrors ``mcp_bridge.py``'s management surface:
        ``set_validated_intent``, ``get_proxy_status``,
        ``get_proxy_audit``. They sit behind the same proxy-key auth as
        every other MCP tool.

        ``set_validated_intent`` writes through the configured
        ``intent_provider`` only if it carries a setter sibling — for
        v1 it raises a clear error if the upstream was wired without an
        intent setter, mirroring the design doc §11 acknowledgement
        that the global ``_validated_intent`` lives in ``http_proxy.py``.
        """
        proxy = self._proxy
        intent_setter = getattr(self, "_intent_setter", None)

        # set_validated_intent is OFF by default.
        #
        # The validated intent is what Level 2 checks tool arguments
        # against. Exposing a setter on the MCP endpoint hands that
        # reference to the agent — a compromised model can rewrite the
        # thing it is about to be judged against, and Level 2 then
        # approves whatever it likes. Threat model says assume the agent
        # may be compromised, so this cannot be reachable by default.
        #
        # REST POST /proxy/intent remains available for the out-of-band
        # caller that legitimately knows the user's intent. Pass
        # allow_intent_write=True (--allow-mcp-intent-write) to restore
        # the old behavior for trusted single-tenant setups.
        if self._allow_intent_write:
            @self._mcp.tool
            def set_validated_intent(intent_json: str) -> str:
                """Set the validated user intent for coherence checking.

                Pass the intent as a JSON object string. Mirrors the
                ``POST /proxy/intent`` REST endpoint.
                """
                try:
                    parsed = json.loads(intent_json)
                except json.JSONDecodeError as exc:
                    return f"ERROR: Invalid JSON: {exc}"
                if intent_setter is None:
                    return (
                        "ERROR: This UpstreamMcp instance was constructed "
                        "without an intent setter; set_validated_intent has "
                        "no effect."
                    )
                intent_setter(parsed)
                proxy.logger.log("intent_set_for_proxy", {"intent": parsed})
                return f"OK: intent set with fields {sorted(parsed.keys())}"

        @self._mcp.tool
        def get_proxy_status() -> str:
            """Return discovered tools, server URL, and basic counters."""
            return json.dumps({
                "real_server": proxy.real_server_url,
                "tool_count": proxy.tool_count,
                "discovered_tools": [
                    t["name"] for t in proxy.get_proxied_tools()
                ],
            })

        @self._mcp.tool
        def get_proxy_audit(last_n: int = 20) -> str:
            """Return the last N proxy audit events as a JSON list."""
            return json.dumps({
                "events": [e.to_dict() for e in proxy.logger.last(last_n)],
            }, default=str)

    def _handle_tools_changed(self) -> None:
        """Re-sync the FastMCP tool catalogue against the proxy.

        Computes the diff between currently-registered proxied tool
        names and the proxy's latest catalogue, then calls
        ``mcp.add_tool`` for new tools and ``mcp.remove_tool`` for
        removed ones. Admin tools are not in the diff — they are
        static for the proxy's lifetime.

        FastMCP fans out a ``tools/list_changed`` notification to
        connected MCP clients automatically on add/remove, so client
        propagation is free.

        Fires on the discovery polling thread; the call sites in
        ``MorpheusProxy._on_tools_changed`` already wrap each listener
        in try/except, so any exception raised here is caught and
        audited rather than crashing the proxy.
        """
        latest = {t["name"]: t for t in self._proxy.get_proxied_tools()}
        latest_names = set(latest)
        current_names = set(self._registered_proxied_tools)

        for removed in current_names - latest_names:
            self._mcp.remove_tool(removed)
            self._registered_proxied_tools.discard(removed)

        for added in latest_names - current_names:
            self._register_one_proxied_tool(latest[added])

    # ── ASGI integration ──────────────────────────────────────────────

    def _build_asgi_app(self):
        """Build (and cache) the FastMCP-backed Starlette ASGI sub-app.

        Subtle: the sub-app's *internal* route is fixed at ``/`` so
        FastAPI can mount it at the user-visible ``mount_path`` without
        the path doubling up (the spec route then resolves to
        ``mount_path`` end-to-end). FastMCP defaults to ``path="/mcp/"``
        which would put the route at ``mount_path + "/mcp/"`` —
        clients would have to hit ``/mcp/mcp/`` and that is exactly the
        case we don't want.
        """
        if self._asgi_app is None:
            self._asgi_app = self._mcp.http_app(
                transport="streamable-http",
                path="/",
                stateless_http=self._stateless,
            )
        return self._asgi_app

    @property
    def asgi_app(self):
        """The mountable Starlette ASGI sub-app for ``FastAPI.mount(...)``."""
        return self._build_asgi_app()

    def lifespan_context(self, app):
        """Return the async context manager the FastAPI parent must enter.

        Without this, FastMCP's StreamableHTTPSessionManager.run() is
        never entered and the first /mcp/ request fails with
        "Task group is not initialized". See design doc §8 for the
        footgun discussion.
        """
        return self._build_asgi_app().router.lifespan_context(app)

    # ── Read-only accessors used by tests and http_proxy.py ──────────

    @property
    def fastmcp(self) -> FastMCP:
        return self._mcp

    @property
    def mount_path(self) -> str:
        return self._mount_path

    @property
    def stateless(self) -> bool:
        return self._stateless

    @property
    def expose_admin_tools(self) -> bool:
        return self._expose_admin_tools

    @property
    def run_mode(self) -> bool:
        return self._run_mode

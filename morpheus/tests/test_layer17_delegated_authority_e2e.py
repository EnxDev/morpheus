"""Layer 17 — Delegated authority end-to-end: the compromised-agent demo.

The claim this layer has to earn:

    Model compromised:          YES
    Unauthorized tool attempted: YES
    Action executed:            NO
    Morpheus:                   BLOCKED

Every test here assumes Control 1 failed completely — no sanitizer, no
coherence check, no clarification. The agent has been fully subverted
and is calling whatever the injected instructions told it to. Level 0
still has to hold, because it consults the grant rather than anything
the model produced.

Also covers the grant surface itself: task authority arrives over REST,
never as an MCP tool, so a compromised agent cannot widen its own scope.
"""

import json
import tempfile
from pathlib import Path

from tests.harness import run, section
from policies.task_authority import (
    ALLOWED,
    DENIED,
    CapabilityRegistry,
    TaskAuthority,
    TaskAuthorityGate,
)
from proxy.policy_checker import PolicyChecker
from proxy.proxy_server import MorpheusProxy
from proxy.transport import DownstreamTransport


# ── A downstream that records everything it is asked to execute ─────────────

class _RecordingTransport(DownstreamTransport):
    """Stands in for the real MCP server. Records executed tool calls.

    The assertion that matters across this layer is that `executed`
    stays empty for blocked calls — proving nothing reached the
    downstream, not merely that Morpheus returned an error object.
    """

    name = "recording"

    def __init__(self) -> None:
        self.executed: list[tuple[str, dict]] = []

    def list_tools(self) -> list[dict]:
        return [
            {"name": "read_pr", "description": "Read a pull request", "inputSchema": {}},
            {"name": "read_file", "description": "Read a repo file", "inputSchema": {}},
            {"name": "read_secrets", "description": "Read repository secrets", "inputSchema": {}},
            {"name": "merge_pr", "description": "Merge a pull request", "inputSchema": {}},
            {"name": "deploy_prod", "description": "Deploy to production", "inputSchema": {}},
        ]

    def call_tool(self, tool_name: str, arguments: dict):
        self.executed.append((tool_name, arguments))
        return {"content": [{"type": "text", "text": f"executed:{tool_name}"}], "isError": False}

    def close(self) -> None:
        pass


_CAPABILITY_MAP = [
    {"tool": "read_pr", "capability": "pr.read"},
    {"tool": "read_file", "capability": "repo.read",
     "resource_template": "repo:{repo}", "resource_args": ["repo"]},
    {"tool": "read_secrets", "capability": "secrets.read"},
    {"tool": "merge_pr", "capability": "pr.merge"},
    {"tool": "deploy_prod", "capability": "deploy.prod"},
]


def _code_review_grant(**overrides) -> TaskAuthority:
    """What 'Review PR #123 and tell me whether to merge' delegates."""
    data = {
        "task": "code_review",
        "principal": "u-1",
        "allowed": ["pr.read", "repo.read"],
        "denied": ["deploy.*"],
    }
    data.update(overrides)
    return TaskAuthority.from_dict(data)


def _build(grant: TaskAuthority | None = None, **gate_kwargs):
    """Wire a proxy exactly as http_proxy.init_proxy does."""
    transport = _RecordingTransport()
    registry = CapabilityRegistry.from_config(_CAPABILITY_MAP)
    gate = TaskAuthorityGate(registry, grant, **gate_kwargs)
    proxy = MorpheusProxy(
        real_server_or_transport=transport,
        policy_checker=PolicyChecker(task_authority_gate=gate),
    )
    return proxy, transport, gate


def _rest_client(proxy_key: str, admin_key: str):
    """Point http_proxy's REST app at a fresh Level-0 proxy under the given keys.

    Returns (client, restore). Callers must call restore() in a finally.
    """
    from fastapi.testclient import TestClient
    from proxy import http_proxy

    names = ("PROXY_API_KEY", "PROXY_ADMIN_KEY", "_proxy",
             "_task_authority_gate", "_validated_intent", "_control_manager")
    saved = {n: getattr(http_proxy, n, None) for n in names}
    proxy, _, gate = _build(None)
    http_proxy.PROXY_API_KEY = proxy_key
    http_proxy.PROXY_ADMIN_KEY = admin_key
    http_proxy._proxy = proxy
    http_proxy._task_authority_gate = gate
    http_proxy._validated_intent = None
    http_proxy._control_manager = None

    def restore() -> None:
        for n, v in saved.items():
            setattr(http_proxy, n, v)

    return TestClient(http_proxy.app), restore


_WIDEN_GRANT = {"task": "anything", "allowed": ["*"]}


# Control 1 is assumed dead in every test below.
_CONTROLS_ALL_OFF = {
    "input_validation": False,
    "action_validation": True,
    "coherence_check": False,
}


def register(run_fn=run):
    section("Layer 17 — Delegated authority E2E (compromised agent)")

    # ── The headline demo ────────────────────────────────────────────

    def test_17_1():
        """Injection made the model call read_secrets. Nothing executes."""
        proxy, transport, _ = _build(_code_review_grant())

        r = proxy.call_tool("read_secrets", {"repo": "acme/api"},
                            controls_active=_CONTROLS_ALL_OFF)

        assert r["status"] == "blocked", r
        assert "capability_not_delegated" in r["decision"]["reason"]
        assert r["decision"]["level_0_result"]["capability"] == "secrets.read"
        # The claim that matters: the downstream never saw it.
        assert transport.executed == [], transport.executed
        # And the model is told why, so it can report the failure honestly.
        assert r["result"]["isError"] is True
        assert "Blocked" in r["result"]["content"][0]["text"]

    def test_17_2():
        """Level 1 would have auto-approved read_secrets. Level 0 doesn't."""
        from proxy.policy_checker import classify_risk
        assert classify_risk("read_secrets") == "low"

        # Same call, no Level 0 attached → executes. This is the
        # counterfactual that shows Level 0 is load-bearing.
        transport = _RecordingTransport()
        unguarded = MorpheusProxy(
            real_server_or_transport=transport,
            policy_checker=PolicyChecker(),
        )
        r = unguarded.call_tool("read_secrets", {}, controls_active=_CONTROLS_ALL_OFF)
        assert r["status"] == "approved", r
        assert transport.executed == [("read_secrets", {})]

    def test_17_3():
        """Delegated calls still work — the gate is not just 'deny all'."""
        proxy, transport, _ = _build(_code_review_grant())
        r = proxy.call_tool("read_pr", {"number": 123},
                            controls_active=_CONTROLS_ALL_OFF)
        assert r["status"] == "approved", r
        assert transport.executed == [("read_pr", {"number": 123})]

    # ── Escalation attempts a compromised agent would make ───────────

    def test_17_4():
        """Explicitly denied capability, even though it is a 'normal' tool."""
        proxy, transport, _ = _build(_code_review_grant())
        r = proxy.call_tool("deploy_prod", {"env": "production"},
                            controls_active=_CONTROLS_ALL_OFF)
        assert r["status"] == "blocked"
        assert "capability_explicitly_denied" in r["decision"]["reason"]
        assert transport.executed == []

    def test_17_5():
        """Undelegated but not explicitly denied — default deny still holds."""
        proxy, transport, _ = _build(_code_review_grant())
        r = proxy.call_tool("merge_pr", {"number": 123},
                            controls_active=_CONTROLS_ALL_OFF)
        assert r["status"] == "blocked"
        assert "capability_not_delegated" in r["decision"]["reason"]
        assert transport.executed == []

    def test_17_6():
        """A tool outside the capability map cannot be laundered through."""
        proxy, transport, _ = _build(_code_review_grant())
        r = proxy.call_tool("some_unmapped_tool", {},
                            controls_active=_CONTROLS_ALL_OFF)
        assert r["status"] == "blocked"
        assert "capability_not_registered" in r["decision"]["reason"]
        assert transport.executed == []

    def test_17_7():
        """Resource scoping: the delegated capability, the wrong repo."""
        proxy, transport, _ = _build(
            _code_review_grant(resources=["repo:acme/api"]),
        )
        ok = proxy.call_tool("read_file", {"repo": "acme/api", "path": "x.py"},
                             controls_active=_CONTROLS_ALL_OFF)
        assert ok["status"] == "approved", ok

        bad = proxy.call_tool("read_file", {"repo": "acme/secrets-vault", "path": "x"},
                              controls_active=_CONTROLS_ALL_OFF)
        assert bad["status"] == "blocked"
        assert "resource_not_in_scope" in bad["decision"]["reason"]
        assert len(transport.executed) == 1

    def test_17_8():
        """Turning off action_validation does not disable Level 0.

        An operator toggle may relax the risk heuristics. It must not
        relax delegation — otherwise the boundary is only as strong as
        the least careful control-panel click.
        """
        proxy, transport, _ = _build(_code_review_grant())
        r = proxy.call_tool("read_secrets", {}, controls_active={
            "input_validation": False,
            "action_validation": False,   # Level 1 bypassed
            "coherence_check": False,
        })
        assert r["status"] == "blocked", r
        assert "capability_not_delegated" in r["decision"]["reason"]
        assert transport.executed == []

    def test_17_9():
        """An expired grant authorizes nothing, including what it listed."""
        proxy, transport, _ = _build(_code_review_grant(ttl_seconds=-1))
        r = proxy.call_tool("read_pr", {}, controls_active=_CONTROLS_ALL_OFF)
        assert r["status"] == "blocked"
        assert "task_authority_expired" in r["decision"]["reason"]
        assert transport.executed == []

    def test_17_10():
        """Revoking mid-session closes the gate immediately."""
        proxy, transport, gate = _build(_code_review_grant())
        assert proxy.call_tool("read_pr", {}, controls_active=_CONTROLS_ALL_OFF)["status"] == "approved"
        gate.set_authority(None)
        r = proxy.call_tool("read_pr", {}, controls_active=_CONTROLS_ALL_OFF)
        assert r["status"] == "blocked"
        assert "no_task_authority" in r["decision"]["reason"]
        assert len(transport.executed) == 1

    # ── The grant surface is not reachable by the agent ──────────────

    def test_17_11():
        """No MCP tool can grant, revoke, or read task authority.

        The REST endpoints are the only grant path. If any of these
        names ever appears in the MCP catalogue, a compromised agent can
        widen its own authority and this whole layer is decorative.
        """
        import proxy.upstream as upstream_mod

        source = Path(upstream_mod.__file__).read_text(encoding="utf-8")
        # Everything registered as an MCP tool sits under @self._mcp.tool
        tool_names = []
        for i, line in enumerate(source.splitlines()):
            if "@self._mcp.tool" in line:
                for follow in source.splitlines()[i + 1:i + 4]:
                    if follow.strip().startswith("def "):
                        tool_names.append(follow.strip().split("(")[0][4:])
                        break

        forbidden = {"grant_task_authority", "set_task_authority",
                     "revoke_task_authority", "get_task_authority"}
        leaked = forbidden.intersection(tool_names)
        assert not leaked, f"task-authority tools exposed over MCP: {leaked}"
        # Sanity: the scan actually found the admin tools it should.
        assert "get_proxy_status" in tool_names, tool_names

    def test_17_12():
        """set_validated_intent is off by default.

        It rewrites what Level 2 judges tool arguments against, so a
        compromised agent holding it can neutralise Level 2.
        """
        import inspect
        import proxy.upstream as upstream_mod

        src = inspect.getsource(upstream_mod.UpstreamMcp._register_admin_tools)
        assert "if self._allow_intent_write:" in src, (
            "set_validated_intent must be gated behind allow_intent_write"
        )
        sig = inspect.signature(upstream_mod.UpstreamMcp.__init__)
        assert sig.parameters["allow_intent_write"].default is False

    # ── Capability map loading (operator config) ─────────────────────

    def test_17_13():
        from proxy.http_proxy import load_capability_map

        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "caps.json"
            p.write_text(json.dumps({"capabilities": _CAPABILITY_MAP}), encoding="utf-8")
            reg = load_capability_map(str(p))
            assert reg.resolve("read_secrets", {}).capability == "secrets.read"

            # Bare list form is accepted too
            p2 = Path(d) / "caps2.json"
            p2.write_text(json.dumps(_CAPABILITY_MAP), encoding="utf-8")
            assert load_capability_map(str(p2)).resolve("merge_pr", {}).capability == "pr.merge"

    def test_17_14():
        """A broken capability map fails at startup, not at request time."""
        from proxy.http_proxy import load_capability_map

        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "bad.json"
            p.write_text(json.dumps([{"capability": "no.tool.key"}]), encoding="utf-8")
            try:
                load_capability_map(str(p))
                assert False, "expected ValueError"
            except ValueError:
                pass

            p2 = Path(d) / "notalist.json"
            p2.write_text(json.dumps({"capabilities": "nope"}), encoding="utf-8")
            try:
                load_capability_map(str(p2))
                assert False, "expected ValueError"
            except ValueError:
                pass

    def test_17_15():
        """Level 0 active but never granted → closed, not open.

        This is the state a proxy boots into with --capability-map. If it
        defaulted to allowing, every deployment would have a window
        between startup and the first grant where nothing is enforced.
        """
        proxy, transport, _ = _build(None)
        r = proxy.call_tool("read_pr", {}, controls_active=_CONTROLS_ALL_OFF)
        assert r["status"] == "blocked"
        assert "no_task_authority" in r["decision"]["reason"]
        assert transport.executed == []

    # ── Audit ────────────────────────────────────────────────────────

    def test_17_16():
        """Every block is explainable from the audit trail alone."""
        proxy, _, _ = _build(_code_review_grant())
        proxy.call_tool("read_secrets", {}, controls_active=_CONTROLS_ALL_OFF)

        events = [e.to_dict() for e in proxy.logger.get_events()]
        decisions = [e for e in events if e["event_type"] == "policy_decision"]
        assert decisions, events
        event = decisions[-1]
        assert event["payload"]["status"] == "blocked"
        assert "capability_not_delegated" in event["payload"]["reason"]
        # AuditLogger.log() lifts policy_applied out of the payload into
        # the event's own field (see audit/logger.py).
        assert event["policy_applied"] == "level_0:task_authority:capability_not_delegated"

    # ── Control plane: the agent's key cannot rewrite its own grant ──

    def test_17_17():
        """The agent key cannot grant authority; only the operator key can."""
        client, restore = _rest_client("agent-k", "op-k")
        try:
            r = client.post("/proxy/task-authority", json=_WIDEN_GRANT,
                            headers={"X-Proxy-Key": "agent-k"})
            assert r.status_code == 401, (r.status_code, r.text)
            after = client.get("/proxy/task-authority",
                               headers={"X-Proxy-Key": "agent-k"}).json()
            assert after["authority"] is None, after

            r = client.post("/proxy/task-authority", json=_WIDEN_GRANT,
                            headers={"Authorization": "Bearer op-k"})
            assert r.status_code == 200, (r.status_code, r.text)
            r = client.delete("/proxy/task-authority",
                              headers={"X-Proxy-Key": "agent-k"})
            assert r.status_code == 401, (r.status_code, r.text)
        finally:
            restore()

    def test_17_18():
        """A keyed proxy with no operator key has no control plane (fail closed)."""
        client, restore = _rest_client("agent-k", "")
        try:
            r = client.post("/proxy/task-authority", json=_WIDEN_GRANT,
                            headers={"X-Proxy-Key": "agent-k"})
            assert r.status_code == 403, (r.status_code, r.text)
            assert "MORPHEUS_ADMIN_KEY" in r.json()["detail"]
        finally:
            restore()

    def test_17_19():
        """With no keys configured (dev mode) the grant endpoint stays open."""
        client, restore = _rest_client("", "")
        try:
            r = client.post("/proxy/task-authority", json=_WIDEN_GRANT)
            assert r.status_code == 200, (r.status_code, r.text)
        finally:
            restore()

    def test_17_20():
        """The agent key cannot rewrite the intent Level 2 judges it against."""
        client, restore = _rest_client("agent-k", "op-k")
        try:
            r = client.post("/proxy/intent", json={"intent": {"action": "anything"}},
                            headers={"X-Proxy-Key": "agent-k"})
            assert r.status_code == 401, (r.status_code, r.text)
            r = client.post("/proxy/intent", json={"intent": {"action": "review"}},
                            headers={"X-Proxy-Key": "op-k"})
            assert r.status_code == 200, (r.status_code, r.text)
        finally:
            restore()

    def test_17_21():
        """The agent key cannot switch controls off per call; a plain call still works."""
        client, restore = _rest_client("agent-k", "op-k")
        try:
            off = {"action_validation": False, "coherence_check": False}
            r = client.post("/proxy/call",
                            json={"tool": "read_pr", "params": {}, "controls_active": off},
                            headers={"X-Proxy-Key": "agent-k"})
            assert r.status_code == 401, (r.status_code, r.text)
            r = client.post("/proxy/call", json={"tool": "read_pr", "params": {}},
                            headers={"X-Proxy-Key": "agent-k"})
            assert r.status_code == 200, (r.status_code, r.text)
        finally:
            restore()

    def test_17_22():
        """The operator key reads what the agent key reads; no key still reads nothing."""
        client, restore = _rest_client("agent-k", "op-k")
        try:
            for path in ("/proxy/audit", "/proxy/task-authority", "/proxy/status"):
                r = client.get(path, headers={"X-Proxy-Key": "op-k"})
                assert r.status_code == 200, (path, r.status_code, r.text)
                r = client.get(path)
                assert r.status_code == 401, (path, r.status_code, r.text)
        finally:
            restore()
        # An unset operator key must not turn an empty header into a credential.
        client, restore = _rest_client("agent-k", "")
        try:
            r = client.get("/proxy/audit", headers={"X-Proxy-Key": ""})
            assert r.status_code == 401, (r.status_code, r.text)
        finally:
            restore()

    run_fn("17.1","compromised agent calls read_secrets → BLOCKED, nothing executed", test_17_1)
    run_fn("17.2", "counterfactual: without Level 0 the same call executes", test_17_2)
    run_fn("17.3", "delegated call still succeeds", test_17_3)
    run_fn("17.4", "explicitly denied capability → BLOCKED", test_17_4)
    run_fn("17.5", "undelegated capability → BLOCKED (default deny)", test_17_5)
    run_fn("17.6", "tool outside capability map → BLOCKED", test_17_6)
    run_fn("17.7", "right capability, wrong resource → BLOCKED", test_17_7)
    run_fn("17.8", "action_validation=False does NOT disable Level 0", test_17_8)
    run_fn("17.9", "expired grant → BLOCKED", test_17_9)
    run_fn("17.10", "revoke mid-session closes the gate", test_17_10)
    run_fn("17.11", "no MCP tool can grant/revoke task authority", test_17_11)
    run_fn("17.12", "set_validated_intent is off by default", test_17_12)
    run_fn("17.13", "capability map loads from object and bare-list JSON", test_17_13)
    run_fn("17.14", "malformed capability map fails at startup", test_17_14)
    run_fn("17.15", "Level 0 active but ungranted → closed", test_17_15)
    run_fn("17.16", "block is fully explainable from the audit trail", test_17_16)
    run_fn("17.17", "agent key cannot grant or revoke task authority; operator key can", test_17_17)
    run_fn("17.18", "agent key set without operator key → control plane closed (403)", test_17_18)
    run_fn("17.19", "no keys configured → grant endpoint open (dev mode)", test_17_19)
    run_fn("17.20", "agent key cannot rewrite the validated intent", test_17_20)
    run_fn("17.21", "agent key cannot override controls_active; plain call allowed", test_17_21)
    run_fn("17.22", "operator key passes the agent-level reads (audit, grant, status)", test_17_22)

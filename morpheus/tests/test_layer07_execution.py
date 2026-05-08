"""Layer 7 — Execution"""

from tests.harness import run, section
from domain.registry import DomainRegistry
from execution.plan import build_plan
from execution.engine import execute_plan
from execution.review import PlanReviewer
from audit.logger import AuditLogger


def register(run_fn=run):
    section("Layer 7 — Execution")

    def test_7_1():
        config = DomainRegistry.default()
        plan = build_plan("query_chart", config)
        assert len(plan) > 0
        assert all("step" in s and "type" in s for s in plan)

    def test_7_2():
        config = DomainRegistry.default()
        for action in ["query_chart", "export_csv", "save_dashboard", "compare_periods"]:
            plan = build_plan(action, config)
            assert len(plan) > 0, f"No plan for {action}"

    def test_7_3():
        # Post-resolver-swap: execute_plan resolves arguments first, then
        # dispatches each ResolvedCall through MorpheusProxy.call_tool.
        # This test runs against a stub-backed proxy (no real downstream),
        # which exercises the resolution path end-to-end and surfaces the
        # documented "no backend configured" boundary at dispatch time.
        from intent.schema import DynamicIntent, Hypothesis
        from proxy.proxy_server import MorpheusProxy

        config = DomainRegistry.default()
        plan = build_plan("query_chart", config)
        capability = next(c for c in config.capabilities if c.action == "query_chart")

        # Build a fully-resolved intent so resolution succeeds and the
        # failure surfaces at dispatch (the stub transport), not earlier.
        intent_data = {
            f.name: [Hypothesis(value=f"val_{f.name}", confidence=0.95)]
            for f in config.fields
        }
        intent = DynamicIntent(config.field_names, intent_data)

        proxy = MorpheusProxy()  # StubTransport — empty catalogue
        logger = AuditLogger()
        ok = execute_plan(
            plan, logger,
            intent=intent,
            capability=capability,
            domain_config=config,
            proxy=proxy,
            controls_active={"action_validation": True, "coherence_check": True},
        )

        events = [e.event_type for e in logger.get_events()]
        assert ok is False, "stub-backed dispatch must not report plan success"
        # Resolution phase should fail-fast on schema_absent: the stub
        # proxy's get_proxied_tools() returns [], so schema_lookup yields
        # None, and resolve_step_arguments returns ResolutionError(
        # reason='schema_absent') for the first step. No step_started
        # events should fire.
        assert "plan_resolution_started" in events
        assert "arguments_resolution_failed" in events
        assert "plan_resolution_complete" in events
        assert "step_started" not in events, (
            "Resolution failed; no step_started should fire (fail-fast)"
        )

    def test_7_4():
        config = DomainRegistry.default()
        plan = build_plan("query_chart", config)
        reviewer = PlanReviewer()
        result = reviewer.review(plan, "query_chart")
        assert result.approved is True
        assert len([i for i in result.issues if i.severity == "error"]) == 0

    def test_7_5():
        config = DomainRegistry.default()
        reviewer = PlanReviewer()
        for action in ["query_chart", "export_csv", "save_dashboard", "compare_periods"]:
            plan = build_plan(action, config)
            result = reviewer.review(plan, action)
            assert result.approved is True, f"Plan for {action} was blocked: {result.issues}"

    def test_7_6():
        reviewer = PlanReviewer()
        result = reviewer.review([], "empty_action")
        assert result.blocked is True
        assert any("empty" in i.description.lower() for i in result.issues)

    def test_7_7():
        reviewer = PlanReviewer(constraints={"max_plan_steps": 3, "max_total_timeout_ms": 999999, "max_side_effect_steps": 99, "max_retries_per_step": 99})
        plan = [{"step": f"s{i}", "type": "pure", "timeout_ms": 100} for i in range(5)]
        result = reviewer.review(plan, "test")
        assert result.blocked is True
        assert any("exceeds max" in i.description for i in result.issues)

    def test_7_8():
        reviewer = PlanReviewer(constraints={"max_total_timeout_ms": 1000, "max_plan_steps": 99, "max_side_effect_steps": 99, "max_retries_per_step": 99})
        plan = [
            {"step": "fast", "type": "pure", "timeout_ms": 500},
            {"step": "slow", "type": "side_effect", "timeout_ms": 800},
        ]
        result = reviewer.review(plan, "test")
        assert result.blocked is True
        assert any("timeout" in i.description.lower() for i in result.issues)

    def test_7_9():
        config = DomainRegistry.default()
        plan = build_plan("query_chart", config)
        reviewer = PlanReviewer()
        result = reviewer.review(plan, "query_chart")
        s = result.plan_summary
        assert s["action"] == "query_chart"
        assert s["total_steps"] == len(plan)
        assert "has_side_effects" in s

    run_fn("7.1", "build_plan returns steps for query_chart", test_7_1)
    run_fn("7.2", "build_plan returns steps for all 4 actions", test_7_2)
    run_fn("7.3", "execute_plan logs step events", test_7_3)
    run_fn("7.4", "PlanReviewer approves valid plan", test_7_4)
    run_fn("7.5", "PlanReviewer approves all 4 domain plans", test_7_5)
    run_fn("7.6", "PlanReviewer blocks empty plan", test_7_6)
    run_fn("7.7", "PlanReviewer blocks plan exceeding max steps", test_7_7)
    run_fn("7.8", "PlanReviewer blocks plan exceeding total timeout", test_7_8)
    run_fn("7.9", "PlanReviewer summary includes correct metadata", test_7_9)

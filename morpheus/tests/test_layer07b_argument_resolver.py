"""Layer 7b — Argument Resolver"""

from tests.harness import run, section

from intent.schema import DynamicIntent
from domain.config import (
    CapabilityDefinition,
    DomainConfig,
    FieldDefinition,
)
from execution.argument_resolver import (
    resolve_field_value,
    resolve_step_arguments,
    resolve_plan,
    _type_matches,
    ResolvedCall,
    ResolutionError,
    FieldResolutionError,
    PlanResolution,
)


# ──── Helpers ─────────────────────────────────────────────────────

def _make_intent(field_map: dict) -> DynamicIntent:
    """field_map: {field_name: [(value, confidence), ...]}"""
    data = {}
    fields = []
    for name, hyps in field_map.items():
        fields.append(name)
        data[name] = [
            {"value": v, "confidence": c} for (v, c) in hyps
        ]
    return DynamicIntent.from_dict(data, fields)


def _make_field_def(
    name: str,
    threshold: float = 0.7,
    ambiguity_threshold: float = 0.1,
) -> FieldDefinition:
    return FieldDefinition(
        name=name,
        label=name,
        description=f"test field {name}",
        threshold=threshold,
        weight=1.0,
        priority=1,
        ambiguity_threshold=ambiguity_threshold,
    )


def _make_capability(
    action: str = "test_action",
    arg_mappings: dict | None = None,
) -> CapabilityDefinition:
    return CapabilityDefinition(
        action=action,
        field_weights={},
        min_score=0.5,
        match_fields={},
        arg_mappings=arg_mappings or {},
    )


def _make_domain(field_defs: list | None = None) -> DomainConfig:
    return DomainConfig(
        name="test",
        domain_description="test",
        fields=field_defs or [],
        capabilities=[],
    )


# ──── Registration ────────────────────────────────────────────────

def register(run_fn=run):
    section("Layer 7b — Argument Resolver")

    # ── Field-level (decision #2) + type coercion (decision #4) ──

    def test_7b_1():
        intent = _make_intent({"measure": [("revenue", 0.95)]})
        result = resolve_field_value(
            "measure", intent, _make_field_def("measure", threshold=0.7),
        )
        assert result == ("revenue", 0.95), f"got {result}"

    def test_7b_2():
        intent = _make_intent({"measure": []})
        result = resolve_field_value(
            "measure", intent, _make_field_def("measure"),
        )
        assert isinstance(result, FieldResolutionError)
        assert result.reason == "no_hypotheses"

    def test_7b_3():
        intent = _make_intent({"measure": [("revenue", 0.5)]})
        result = resolve_field_value(
            "measure", intent, _make_field_def("measure", threshold=0.7),
        )
        assert isinstance(result, FieldResolutionError)
        assert "below_threshold" in result.reason

    def test_7b_4():
        # gap = 0.05, ambiguity_threshold = 0.1 → unresolved
        intent = _make_intent({"measure": [
            ("revenue", 0.85),
            ("profit",  0.80),
        ]})
        result = resolve_field_value(
            "measure", intent,
            _make_field_def("measure", threshold=0.7, ambiguity_threshold=0.1),
        )
        assert isinstance(result, FieldResolutionError)
        assert "unresolved_ambiguity" in result.reason

    def test_7b_5():
        # Tied confidences with positive ambiguity_threshold → gap=0 fails
        intent = _make_intent({"measure": [
            ("revenue", 0.85),
            ("profit",  0.85),
        ]})
        result = resolve_field_value(
            "measure", intent,
            _make_field_def("measure", threshold=0.7, ambiguity_threshold=0.05),
        )
        assert isinstance(result, FieldResolutionError)
        assert "unresolved_ambiguity" in result.reason

    def test_7b_6():
        # Patch 4: bool rejected for both integer and number
        assert _type_matches(42, "integer") is True
        assert _type_matches(True, "integer") is False
        assert _type_matches(3.14, "number") is True
        assert _type_matches(True, "number") is False
        assert _type_matches("anything", None) is True

    # ── Step-level (decisions #1, #3, #5) ──

    def test_7b_7():
        # Decision #3: schema_absent → ResolutionError(schema_absent)
        intent = _make_intent({"measure": [("revenue", 0.95)]})
        result = resolve_step_arguments(
            step={"step": "query_chart", "type": "pure"},
            intent=intent,
            capability=_make_capability(action="query_chart"),
            domain_config=_make_domain([_make_field_def("measure")]),
            tool_schema=None,
        )
        assert isinstance(result, ResolutionError)
        assert result.reason == "schema_absent"

    def test_7b_8():
        # Decision #1: name-match fallback when arg_mappings empty
        intent = _make_intent({"measure": [("revenue", 0.95)]})
        schema = {
            "type": "object",
            "properties": {"measure": {"type": "string"}},
            "required": ["measure"],
        }
        result = resolve_step_arguments(
            step={"step": "query_chart", "type": "pure"},
            intent=intent,
            capability=_make_capability(action="query_chart"),
            domain_config=_make_domain([_make_field_def("measure")]),
            tool_schema=schema,
        )
        assert isinstance(result, ResolvedCall)
        assert result.arguments == {"measure": "revenue"}
        assert result.confidences == {"measure": 0.95}

    def test_7b_9():
        # Decision #1: explicit arg_mappings overrides name-match
        intent = _make_intent({"measure": [("revenue", 0.95)]})
        schema = {
            "type": "object",
            "properties": {"metric": {"type": "string"}},
            "required": ["metric"],
        }
        result = resolve_step_arguments(
            step={"step": "query_chart", "type": "pure"},
            intent=intent,
            capability=_make_capability(
                action="query_chart",
                arg_mappings={"metric": "measure"},
            ),
            domain_config=_make_domain([_make_field_def("measure")]),
            tool_schema=schema,
        )
        assert isinstance(result, ResolvedCall)
        assert result.arguments == {"metric": "revenue"}

    def test_7b_10():
        # Decision #5: missing required field → missing_required
        intent = _make_intent({"measure": []})
        schema = {
            "type": "object",
            "properties": {"measure": {"type": "string"}},
            "required": ["measure"],
        }
        result = resolve_step_arguments(
            step={"step": "query_chart", "type": "pure"},
            intent=intent,
            capability=_make_capability(action="query_chart"),
            domain_config=_make_domain([_make_field_def("measure")]),
            tool_schema=schema,
        )
        assert isinstance(result, ResolutionError)
        assert result.reason == "missing_required"
        assert "measure" in result.missing_fields

    def test_7b_11():
        # Decision #4: type mismatch → type_mismatch error
        intent = _make_intent({"period": [("Q3 2025", 0.95)]})
        schema = {
            "type": "object",
            "properties": {"period": {"type": "integer"}},
            "required": ["period"],
        }
        result = resolve_step_arguments(
            step={"step": "query_chart", "type": "pure"},
            intent=intent,
            capability=_make_capability(action="query_chart"),
            domain_config=_make_domain([_make_field_def("period")]),
            tool_schema=schema,
        )
        assert isinstance(result, ResolutionError)
        assert result.reason == "type_mismatch"
        assert any("period" in v for v in result.schema_violations)

    def test_7b_12():
        # Patch 2: arg_mappings → undeclared domain field; KeyError caught,
        # field_def degrades to None, threshold check bypassed, no crash
        intent = _make_intent({"recipient": [("user@example.com", 0.4)]})
        schema = {
            "type": "object",
            "properties": {"to": {"type": "string"}},
            "required": ["to"],
        }
        result = resolve_step_arguments(
            step={"step": "send_email", "type": "side_effect"},
            intent=intent,
            capability=_make_capability(
                action="send_email",
                arg_mappings={"to": "recipient"},
            ),
            domain_config=_make_domain(field_defs=[]),  # 'recipient' undeclared
            tool_schema=schema,
        )
        assert isinstance(result, ResolvedCall), f"got {result!r}"
        assert result.arguments == {"to": "user@example.com"}

    # ── Plan-level (decision #6) + PlanResolution contract (Patch 3) ──

    def test_7b_13():
        intent = _make_intent({
            "measure": [("revenue", 0.95)],
            "period":  [("Q3", 0.92)],
        })
        domain = _make_domain([
            _make_field_def("measure"),
            _make_field_def("period"),
        ])
        schemas = {
            "step_a": {
                "type": "object",
                "properties": {"measure": {"type": "string"}},
                "required": ["measure"],
            },
            "step_b": {
                "type": "object",
                "properties": {"period": {"type": "string"}},
                "required": ["period"],
            },
        }
        result = resolve_plan(
            plan=[
                {"step": "step_a", "type": "pure"},
                {"step": "step_b", "type": "pure"},
            ],
            intent=intent,
            capability=_make_capability(action="report"),
            domain_config=domain,
            schema_lookup=lambda name: schemas.get(name),
        )
        assert result.error is None
        assert len(result.resolved_calls) == 2
        assert result.resolved_calls[0].tool_name == "step_a"
        assert result.resolved_calls[1].tool_name == "step_b"

    def test_7b_14():
        # Decision #6: fails fast on first unresolvable step
        intent = _make_intent({"measure": [("revenue", 0.95)]})  # period absent
        domain = _make_domain([
            _make_field_def("measure"),
            _make_field_def("period"),
        ])
        schemas = {
            "step_a": {
                "type": "object",
                "properties": {"measure": {"type": "string"}},
                "required": ["measure"],
            },
            "step_b": {
                "type": "object",
                "properties": {"period": {"type": "string"}},
                "required": ["period"],
            },
        }
        result = resolve_plan(
            plan=[
                {"step": "step_a", "type": "pure"},
                {"step": "step_b", "type": "pure"},
            ],
            intent=intent,
            capability=_make_capability(action="report"),
            domain_config=domain,
            schema_lookup=lambda name: schemas.get(name),
        )
        assert result.error is not None
        assert result.error.step_name == "step_b"

    def test_7b_15():
        # Patch 3: resolved_calls empty when error set
        intent = _make_intent({})
        result = resolve_plan(
            plan=[{"step": "step_a", "type": "pure"}],
            intent=intent,
            capability=_make_capability(action="report"),
            domain_config=_make_domain([_make_field_def("measure")]),
            schema_lookup=lambda name: {
                "type": "object",
                "properties": {"measure": {"type": "string"}},
                "required": ["measure"],
            },
        )
        assert result.error is not None
        assert result.resolved_calls == [], (
            "resolved_calls must be empty when error is set "
            "(PlanResolution mutual-exclusion contract)"
        )

    def test_7b_16():
        # schema_lookup is invoked once per step, in plan order
        intent = _make_intent({"measure": [("revenue", 0.95)]})
        looked_up: list[str] = []
        def lookup(tool_name):
            looked_up.append(tool_name)
            return {
                "type": "object",
                "properties": {"measure": {"type": "string"}},
                "required": ["measure"],
            }
        result = resolve_plan(
            plan=[
                {"step": "step_a", "type": "pure"},
                {"step": "step_b", "type": "pure"},
            ],
            intent=intent,
            capability=_make_capability(action="report"),
            domain_config=_make_domain([_make_field_def("measure")]),
            schema_lookup=lookup,
        )
        assert result.error is None
        assert looked_up == ["step_a", "step_b"], f"got {looked_up}"

    # ── Register ──

    run_fn("7b.1",  "field-level: top hypothesis returns (value, confidence)", test_7b_1)
    run_fn("7b.2",  "field-level: empty hypotheses → no_hypotheses",            test_7b_2)
    run_fn("7b.3",  "field-level: top below threshold → below_threshold",       test_7b_3)
    run_fn("7b.4",  "field-level: gap below ambiguity_threshold → unresolved",  test_7b_4)
    run_fn("7b.5",  "field-level: tied confidences with positive amb_threshold",test_7b_5)
    run_fn("7b.6",  "_type_matches: bool rejected for integer + number (P4)",   test_7b_6)
    run_fn("7b.7",  "step-level: schema_absent → ResolutionError",              test_7b_7)
    run_fn("7b.8",  "step-level: name-match fallback when arg_mappings empty",  test_7b_8)
    run_fn("7b.9",  "step-level: explicit arg_mappings overrides name-match",   test_7b_9)
    run_fn("7b.10", "step-level: missing required → missing_required",          test_7b_10)
    run_fn("7b.11", "step-level: type mismatch → type_mismatch",                test_7b_11)
    run_fn("7b.12", "step-level: arg_mappings to undeclared field (P2)",        test_7b_12)
    run_fn("7b.13", "plan-level: happy path across multiple steps",             test_7b_13)
    run_fn("7b.14", "plan-level: fails fast on first unresolvable step",        test_7b_14)
    run_fn("7b.15", "plan-level: resolved_calls empty when error set (P3)",     test_7b_15)
    run_fn("7b.16", "plan-level: schema_lookup invoked per step in order",      test_7b_16)

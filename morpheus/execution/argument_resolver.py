"""
Argument resolver — turns a validated DynamicIntent into concrete
tool-call arguments for downstream dispatch via MorpheusProxy.

Design decisions (locked):
  1. Mapping: capability.arg_mappings (new field), name-match fallback.
  2. Hypothesis selection: top-confidence + deterministic tie-break;
     defensive re-validation against FieldDefinition thresholds.
  3. Schema-absent: refuse. Executor fetches schema at dispatch time;
     absent schema => resolution error => step fails.
  4. Type coercion: none. Mismatch is a resolution error.
  5. Required vs optional: from schema.required when available.
  6. Pipeline location: upfront, before any step executes.
  7. Audit events emitted by the executor (this module returns data
     structures; audit-event emission belongs to the executor).

The resolver is plumbing, not a security layer. It builds the tool
call; MorpheusProxy.check_action enforces D1/D2/D3 on the result.
"""

from dataclasses import dataclass, field
from typing import Any, Callable

from intent.schema import DynamicIntent
from domain.config import (
    CapabilityDefinition,
    DomainConfig,
    FieldDefinition,
)


# ──── Result types ─────────────────────────────────────────────────

@dataclass
class ResolvedCall:
    """A successfully resolved tool call ready for dispatch."""
    step_name: str
    tool_name: str
    arguments: dict[str, Any]
    confidences: dict[str, float]   # per arg_key, source-hypothesis confidence


@dataclass
class FieldResolutionError:
    """Why a single field couldn't be resolved."""
    field_name: str
    reason: str   # no_hypotheses | top_value_is_none |
                  # below_threshold | unresolved_ambiguity


@dataclass
class ResolutionError:
    """Why a step couldn't be resolved."""
    step_name: str
    tool_name: str
    reason: str   # missing_required | schema_absent | type_mismatch
    missing_fields: list[str] = field(default_factory=list)
    schema_violations: list[str] = field(default_factory=list)
    field_errors: list[FieldResolutionError] = field(default_factory=list)


@dataclass
class PlanResolution:
    """Result of resolving a whole plan.

    `resolved_calls` and `error` are mutually exclusive:
      - Full success: error is None; resolved_calls has one entry per
        plan step, in plan order.
      - Any step failure: error is set; resolved_calls is the empty
        list (partial successes from earlier steps are discarded).
        Callers must not act on resolved_calls when error is not None.
    """
    resolved_calls: list[ResolvedCall] = field(default_factory=list)
    error: ResolutionError | None = None


# ──── Field-level helper (decision #2) ─────────────────────────────

def resolve_field_value(
    intent_field_name: str,
    intent: DynamicIntent,
    field_def: FieldDefinition | None,
) -> tuple[Any, float] | FieldResolutionError:
    """Pick the value to use for `intent_field_name`.

    Selection: top confidence, deterministic tie-break by original index.
    Defensive checks against threshold + ambiguity_threshold when
    field_def is available; skipped (degraded) when field_def is None.
    """
    hypotheses = intent.get_hypotheses(intent_field_name)
    if not hypotheses:
        return FieldResolutionError(
            field_name=intent_field_name, reason="no_hypotheses",
        )

    sorted_hyps = sorted(
        enumerate(hypotheses),
        key=lambda ih: (-ih[1].confidence, ih[0]),
    )
    _, top = sorted_hyps[0]

    if top.value is None:
        return FieldResolutionError(
            field_name=intent_field_name, reason="top_value_is_none",
        )

    if field_def is not None:
        if top.confidence < field_def.threshold:
            return FieldResolutionError(
                field_name=intent_field_name,
                reason=f"below_threshold "
                       f"({top.confidence:.2f} < {field_def.threshold:.2f})",
            )
        if len(sorted_hyps) > 1:
            gap = top.confidence - sorted_hyps[1][1].confidence
            if gap < field_def.ambiguity_threshold:
                return FieldResolutionError(
                    field_name=intent_field_name,
                    reason=f"unresolved_ambiguity "
                           f"(gap={gap:.2f} < "
                           f"{field_def.ambiguity_threshold:.2f})",
                )

    return (top.value, top.confidence)


# ──── Type check helper (decision #4) ──────────────────────────────

_JSON_TYPE_TO_PY: dict[str, type | tuple[type, ...]] = {
    "string":  str,
    "integer": int,
    "number":  (int, float),
    "boolean": bool,
    "array":   list,
    "object":  dict,
    "null":    type(None),
}


def _type_matches(value: Any, json_type: str | None) -> bool:
    """Strict — no coercion. None json_type => no constraint => accept.
    Unknown declared types => permissive (don't reject what we
    don't recognize)."""
    if json_type is None:
        return True
    expected = _JSON_TYPE_TO_PY.get(json_type)
    if expected is None:
        return True
    # bool is a subclass of int — guard against accepting True/False
    # for either "integer" or "number" types (Patch 4: symmetric).
    if json_type in ("integer", "number") and isinstance(value, bool):
        return False
    return isinstance(value, expected)


# ──── Step-level resolution (decisions #1, #3, #5) ─────────────────

def resolve_step_arguments(
    step: dict,
    intent: DynamicIntent,
    capability: CapabilityDefinition,
    domain_config: DomainConfig,
    tool_schema: dict | None,
) -> ResolvedCall | ResolutionError:
    """Build the concrete arguments dict for a single step."""
    step_name = step.get("step", "<unnamed>")
    tool_name = step.get("step", capability.action)

    # Decision #3 — refuse on schema absent
    if tool_schema is None:
        return ResolutionError(
            step_name=step_name, tool_name=tool_name, reason="schema_absent",
        )

    schema_props: dict[str, dict] = tool_schema.get("properties", {}) or {}
    required: set[str] = set(tool_schema.get("required", []) or [])

    arguments: dict[str, Any] = {}
    confidences: dict[str, float] = {}
    missing: list[str] = []
    type_violations: list[str] = []
    field_errors: list[FieldResolutionError] = []

    # Decisions #1 + #5 — iterate schema-declared properties
    for prop_name, prop_schema in schema_props.items():
        intent_field = capability.arg_mappings.get(prop_name, prop_name)
        # Patch 2: get_field raises KeyError on unknown names. We
        # deliberately degrade to field_def=None for tool-arg names
        # that don't correspond to a declared domain field —
        # resolution proceeds without the defensive threshold/
        # ambiguity checks for that field. Tighten to a hard error
        # once arg_mappings is mandatory in domain configs.
        try:
            field_def = domain_config.get_field(intent_field)
        except KeyError:
            field_def = None
        result = resolve_field_value(intent_field, intent, field_def)

        if isinstance(result, FieldResolutionError):
            if prop_name in required:
                missing.append(prop_name)
                field_errors.append(result)
            continue

        value, confidence = result

        # Decision #4 — strict type check, no coercion
        prop_type = (
            prop_schema.get("type")
            if isinstance(prop_schema, dict) else None
        )
        if not _type_matches(value, prop_type):
            type_violations.append(
                f"{prop_name}: expected {prop_type}, "
                f"got {type(value).__name__}"
            )
            continue

        arguments[prop_name] = value
        confidences[prop_name] = confidence

    if missing:
        return ResolutionError(
            step_name=step_name, tool_name=tool_name,
            reason="missing_required",
            missing_fields=missing, field_errors=field_errors,
        )
    if type_violations:
        return ResolutionError(
            step_name=step_name, tool_name=tool_name,
            reason="type_mismatch",
            schema_violations=type_violations,
        )

    return ResolvedCall(
        step_name=step_name, tool_name=tool_name,
        arguments=arguments, confidences=confidences,
    )


# ──── Plan-level resolution (decision #6) ──────────────────────────

def resolve_plan(
    plan: list[dict],
    intent: DynamicIntent,
    capability: CapabilityDefinition,
    domain_config: DomainConfig,
    schema_lookup: Callable[[str], dict | None],
) -> PlanResolution:
    """Resolve every step in the plan upfront.

    schema_lookup: callable taking a tool name and returning the tool's
    inputSchema dict, or None if metadata is unavailable.
    """
    resolved: list[ResolvedCall] = []
    for step in plan:
        tool_name = step.get("step", capability.action)
        tool_schema = schema_lookup(tool_name)
        result = resolve_step_arguments(
            step, intent, capability, domain_config, tool_schema,
        )
        if isinstance(result, ResolutionError):
            return PlanResolution(error=result)
        resolved.append(result)
    return PlanResolution(resolved_calls=resolved)

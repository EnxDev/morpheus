"""Execution engine — dispatches resolved tool calls through MorpheusProxy.

Pre-resolver-swap (historical): this module ran a simulated executor
(``run_step``) that returned ``{"status": "ok"}`` regardless of input.
The simulated path was placeholder scaffolding from before the
proxy/Control-2 wiring existed.

Post-resolver-swap (current): ``execute_plan`` is the single dispatch
seam. It owns the entire chain:

    plan + intent + capability + domain  →  resolve_plan(...)
       → for each ResolvedCall:
           → MorpheusProxy.call_tool(tool_name, arguments, intent, controls)
           → which runs Control 2 (L1 + L2 D1/D2/D3)
           → which forwards to the real downstream on approval

The resolver is invoked upfront, before any dispatch. If resolution
fails on step N of M, no ``step_started`` events fire — fail-fast at
resolution time. Once resolution succeeds, every ``ResolvedCall`` is
dispatched through the proxy and Control 2 enforces D1/D2/D3 on the
real argument values (not on the score breakdown from the decision
engine — that was the wiring bug Layer 14.2 was built to catch).

Audit-event ordering on a successful run:

    plan_resolution_started
    arguments_resolved              (one per step, includes confidences)
    plan_resolution_complete        (status=ok, resolved_steps=N)
    step_started                    (one per step)
    step_completed | step_failed
    execution_finished

On resolution failure:

    plan_resolution_started
    arguments_resolution_failed     (with reason + step name + diagnostic fields)
    plan_resolution_complete        (status=failed, failed_step_index=N)
    (NO step_started events follow.)
    execution_aborted

On dispatch failure mid-plan (Control 2 block, transport error,
NoBackendConfiguredError): the failing step gets ``step_failed`` and
``execute_plan`` returns False without dispatching the rest.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import TYPE_CHECKING

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from audit.logger import AuditLogger
from execution.argument_resolver import (
    PlanResolution,
    ResolutionError,
    resolve_plan,
)
from proxy.transport import NoBackendConfiguredError

if TYPE_CHECKING:
    from domain.config import CapabilityDefinition, DomainConfig
    from intent.schema import DynamicIntent
    from proxy.proxy_server import MorpheusProxy


def execute_plan(
    plan: list[dict],
    logger: AuditLogger,
    *,
    intent: "DynamicIntent | None" = None,
    capability: "CapabilityDefinition | None" = None,
    domain_config: "DomainConfig | None" = None,
    proxy: "MorpheusProxy | None" = None,
    controls_active: dict[str, bool] | None = None,
) -> bool:
    """Resolve arguments upfront, then dispatch each step through the proxy.

    Returns True on full plan success, False on any failure (resolution
    or dispatch).

    All keyword args are required for a real run; they default to None
    so callers transitioning to the new shape get a clear startup error
    rather than a silent fallback. Layer 14.2's contract test depends on
    every ``/api/decide`` invocation reaching here with a real proxy —
    callers that pass ``proxy=None`` get an immediate
    ``arguments_resolution_failed`` event with reason ``no_proxy_wired``
    and no dispatch is attempted.
    """
    if proxy is None or intent is None or capability is None or domain_config is None:
        logger.log("arguments_resolution_failed", {
            "reason": "no_proxy_wired" if proxy is None else "missing_resolver_inputs",
            "missing": [
                name for name, value in [
                    ("proxy", proxy),
                    ("intent", intent),
                    ("capability", capability),
                    ("domain_config", domain_config),
                ] if value is None
            ],
        })
        logger.log("plan_resolution_complete", {
            "status": "failed",
            "reason": "missing_inputs",
        })
        logger.log("execution_aborted", {"reason": "missing_inputs"})
        return False

    # ── Resolution phase ─────────────────────────────────────────────
    logger.log("plan_resolution_started", {
        "action": capability.action,
        "step_count": len(plan),
    })

    def _schema_lookup(tool_name: str) -> dict | None:
        for tool in proxy.get_proxied_tools():
            if tool["name"] == tool_name:
                # Discovery normalizes to {"name", "description", "inputSchema", ...}
                return tool.get("inputSchema")
        return None

    resolution = resolve_plan(
        plan=plan,
        intent=intent,
        capability=capability,
        domain_config=domain_config,
        schema_lookup=_schema_lookup,
    )

    if resolution.error is not None:
        # Find step index for the operator's audit trail.
        failed_step_index = next(
            (i for i, s in enumerate(plan) if s.get("step") == resolution.error.step_name),
            -1,
        )
        logger.log("arguments_resolution_failed", {
            "step_name": resolution.error.step_name,
            "tool_name": resolution.error.tool_name,
            "step_index": failed_step_index,
            "reason": resolution.error.reason,
            "missing_fields": resolution.error.missing_fields,
            "schema_violations": resolution.error.schema_violations,
            "field_errors": [
                {"field": fe.field_name, "reason": fe.reason}
                for fe in resolution.error.field_errors
            ],
        })
        logger.log("plan_resolution_complete", {
            "status": "failed",
            "failed_step_index": failed_step_index,
            "reason": resolution.error.reason,
        })
        logger.log("execution_aborted", {
            "reason": "resolution_failed",
            "step_name": resolution.error.step_name,
        })
        return False

    # Resolution succeeded — emit one arguments_resolved event per step,
    # then the completion summary, before any dispatch begins.
    for resolved in resolution.resolved_calls:
        logger.log("arguments_resolved", {
            "step_name": resolved.step_name,
            "tool_name": resolved.tool_name,
            "argument_keys": sorted(resolved.arguments.keys()),
            "confidences": resolved.confidences,
        })
    logger.log("plan_resolution_complete", {
        "status": "ok",
        "resolved_steps": len(resolution.resolved_calls),
    })

    # ── Dispatch phase ───────────────────────────────────────────────
    intent_dict = intent.to_dict()

    for resolved, step in zip(resolution.resolved_calls, plan):
        step_name = resolved.step_name
        max_retries = step.get("retry", 0)

        logger.log("step_started", {
            "step": step_name,
            "type": step.get("type", "unknown"),
            "tool_name": resolved.tool_name,
        })

        succeeded = False
        last_error: str | None = None
        for attempt in range(max_retries + 1):
            try:
                result = proxy.call_tool(
                    tool_name=resolved.tool_name,
                    arguments=resolved.arguments,
                    original_intent=intent_dict,
                    controls_active=controls_active,
                )
            except NoBackendConfiguredError as e:
                # No real downstream configured — fail this step and the plan.
                # Distinct from a transport error: this is a config issue,
                # not a runtime fault, and retrying won't help.
                logger.log("step_failed", {
                    "step": step_name,
                    "tool_name": resolved.tool_name,
                    "reason": "no_backend_configured",
                    "error": str(e),
                })
                return False
            except Exception as e:  # noqa: BLE001 — transport-level errors
                last_error = str(e)
                if attempt < max_retries:
                    logger.log("step_retrying", {
                        "step": step_name,
                        "attempt": attempt + 1,
                        "error": last_error,
                    })
                    continue
                logger.log("step_failed", {
                    "step": step_name,
                    "tool_name": resolved.tool_name,
                    "reason": "transport_error",
                    "error": last_error,
                })
                return False

            # call_tool returned a dict — inspect the proxy's verdict.
            status = result.get("status", "unknown")
            if status == "blocked":
                # Control 2 (L1 or L2 D1/D2/D3) blocked the call.
                # No retry — a block is not a transient error.
                logger.log("step_failed", {
                    "step": step_name,
                    "tool_name": resolved.tool_name,
                    "reason": "control_2_blocked",
                    "decision": result.get("decision", {}),
                })
                return False

            # Approved or bypassed — record the success and move on.
            logger.log("step_completed", {
                "step": step_name,
                "tool_name": resolved.tool_name,
                "status": status,
                "result": result.get("result"),
            })
            succeeded = True
            break

        if not succeeded:
            return False

    return True


if __name__ == "__main__":
    print(
        "execution.engine.execute_plan now requires a wired MorpheusProxy + "
        "intent + capability + domain_config. The simulated standalone path "
        "is gone; see Layer 14.2 for the contract."
    )

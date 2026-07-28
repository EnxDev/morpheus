import json
import os
import sys
from pathlib import Path
from uuid import uuid4

# Ensure project root is on path
sys.path.insert(0, str(Path(__file__).resolve().parent))

from dotenv import load_dotenv
load_dotenv(Path(__file__).resolve().parent / ".env")


from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import PlainTextResponse, JSONResponse
from pydantic import BaseModel, Field
from starlette.middleware.base import BaseHTTPMiddleware

from intent.schema import DynamicIntent
from parser.parser import parse
from parser.sanitizer import sanitize
from parser.session_guard import SessionGuard
from validator.validator import validate, ValidationResult
from policies.confidence_policy import check
from clarifier.clarifier import update_intent, generate_question, get_next_field
from decision_engine.engine import select_action
from execution.plan import build_plan
from execution.engine import execute_plan
from execution.review import PlanReviewer
from audit.logger import AuditLogger, FileAuditSink, ConsoleAuditSink
from domain.registry import DomainRegistry
from domain.config import DomainConfig
from controls import ControlManager
from proxy.proxy_server import MorpheusProxy
from policies.ibac import IntentPolicyMapper, DeterministicEvaluator, TupleTemplate

app = FastAPI(title="Intent Guard")

# Single MorpheusProxy reference for the executor's dispatch path.
# When MORPHEUS_REAL_SERVER is set, a real backend is configured at
# startup. When unset (the default in tests and in dev runs without a
# downstream MCP server), MorpheusProxy(None) constructs a StubTransport
# whose call_tool() raises NoBackendConfiguredError on dispatch — the
# proxy still exists, has an empty catalogue, and the executor surfaces
# the missing-backend condition as a clear audit event rather than a
# silent simulated success.
_real_server = os.environ.get("MORPHEUS_REAL_SERVER", "")
_proxy = MorpheusProxy(_real_server or None)

_plan_reviewer = PlanReviewer()
_ibac_mapper = IntentPolicyMapper()
_ibac_evaluator = DeterministicEvaluator()

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://localhost:5174"],
    allow_credentials=False,
    allow_methods=["GET", "POST", "DELETE"],
    allow_headers=["Content-Type", "Authorization"],
)

# ── Response size guard ───────────────────────────────────────────────────────
# Protects LLM context windows from oversized responses (~100KB limit)
MAX_RESPONSE_BYTES = 100 * 1024  # 100KB


class ResponseSizeGuard(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        response = await call_next(request)
        # Only check JSON API responses, not file downloads
        content_type = response.headers.get("content-type", "")
        if "application/json" in content_type:
            content_length = response.headers.get("content-length")
            if content_length and int(content_length) > MAX_RESPONSE_BYTES:
                return JSONResponse(
                    status_code=413,
                    content={
                        "error": "Response too large",
                        "detail": f"Response exceeds {MAX_RESPONSE_BYTES} bytes. "
                                  "Try reducing the query scope or adding filters.",
                    },
                )
        return response


app.add_middleware(ResponseSizeGuard)

# Configure audit sinks based on environment
_audit_sinks = [ConsoleAuditSink()]
_audit_file = os.environ.get("MORPHEUS_AUDIT_FILE")
if _audit_file:
    _audit_sinks.append(FileAuditSink(_audit_file))

logger = AuditLogger(sinks=_audit_sinks)
control_manager = ControlManager(logger=logger)

# Session guards for cross-iteration anomaly detection in clarification loop
_session_guards: dict[str, SessionGuard] = {}


def _get_config(domain: str | None = None) -> DomainConfig:
    if domain:
        try:
            return DomainRegistry.get(domain)
        except KeyError:
            registered = DomainRegistry.list_domains()
            raise HTTPException(
                status_code=404,
                detail=f"Domain '{domain}' not registered. Available domains: {registered}",
            )
    return DomainRegistry.default()


# ─── Request / Response Models ────────────────────────────────────────────────

class ParseRequest(BaseModel):
    query: str = Field(max_length=10000)
    domain: str | None = Field(default=None, max_length=100, pattern=r'^[a-zA-Z0-9_-]+$')

class ParseResponse(BaseModel):
    intent: dict
    low_confidence: list[str]
    valid: bool
    errors: list[str]
    suspicious: bool = False
    sanitizer_flags: list[str] = []
    questions: dict[str, str] = {}  # field → clarification question

class ClarifyRequest(BaseModel):
    intent: dict
    field: str = Field(max_length=100)
    answer: str = Field(max_length=10000)
    domain: str | None = Field(default=None, max_length=100, pattern=r'^[a-zA-Z0-9_-]+$')
    session_id: str | None = Field(default=None, max_length=200)

class ClarifyResponse(BaseModel):
    intent: dict
    low_confidence: list[str]
    question: str | None = None      # question for next low-confidence field
    next_field: str | None = None    # which field the question is for

class DecideRequest(BaseModel):
    intent: dict
    domain: str | None = Field(default=None, max_length=100, pattern=r'^[a-zA-Z0-9_-]+$')
    session_id: str | None = Field(default=None, max_length=200)
    original_query: str | None = Field(default=None, max_length=10000)

class DecideResponse(BaseModel):
    action: str | None
    score: float
    explained: dict
    audit_log: list[dict]
    action_validation: dict | None = None  # Control 2 result (if enabled)
    plan_review: dict | None = None  # Plan review result (if plan was built)

class RegisterDomainRequest(BaseModel):
    config: dict

class ControlsRequest(BaseModel):
    input_validation: bool | None = None
    action_validation: bool | None = None
    coherence_check: bool | None = None
    reason: str = ""

class ControlsResponse(BaseModel):
    input_validation: bool
    action_validation: bool
    coherence_check: bool


# ─── Endpoints ────────────────────────────────────────────────────────────────

@app.post("/api/parse", response_model=ParseResponse)
async def api_parse(req: ParseRequest):
    config = _get_config(req.domain)
    request_id = str(uuid4())
    logger.log("input_received", {"request_id": request_id, "domain": config.name},
               policy_applied="input_sanitizer")

    # ── Input sanitization (prompt injection defense) ────────────────
    sanitization = sanitize(req.query)
    if sanitization.is_suspicious:
        logger.log("input_suspicious", {
            "request_id": request_id,
            "flags": sanitization.flags,
            "blocked": sanitization.blocked,
        }, policy_applied="input_sanitizer")
    if sanitization.blocked:
        raise HTTPException(status_code=400, detail="Input blocked by safety filter")

    try:
        intent = parse(req.query, config)
    except Exception as e:
        logger.log("parse_failed", {"request_id": request_id, "error": str(e)})
        raise HTTPException(status_code=502, detail="LLM parse service unavailable")

    logger.log("intent_parsed", {"request_id": request_id})

    controls = control_manager.get_controls()

    if controls.input_validation:
        # NOTE: Control 1 gate is not wired here — both validate() and
        # check() return descriptive data; neither blocks. The README
        # and AGENTS.md describe validate() as "Control 1" structural
        # validation, but result.is_valid never enters control flow at
        # this site (it's surfaced in the response and forwarded to the
        # caller). Open architectural question on the Tier-1 backlog:
        # was validate() supposed to gate (missing early-return on
        # is_valid=False + a validation_failed event)? Or is it
        # descriptive by design and the "Control 1" framing in the docs
        # needs to drop the gate-implying label? Resolve once the
        # broader Control-1/Control-2 picture is clearer end-to-end.
        result = validate(intent, config)
        low = check(intent, config)
        decision = "approved"
    else:
        result = ValidationResult(is_valid=True)
        low = []
        decision = "bypassed"

    # Two events — one per logical step. Previously a single
    # "confidence_checked" event carried policy_applied="confidence_policy"
    # for both, which falsely advertised that only confidence was
    # applied. Operators reading the audit trail now see both layers
    # of Control 1 explicitly, with their separate verdicts.
    validator_payload = {
        "request_id": request_id,
        "is_valid": result.is_valid,
        "errors": result.errors,
        "warnings": result.warnings,
        "decision": decision,
        "controls_active": controls.to_dict(),
    }
    logger.log(
        "intent_validated",
        validator_payload,
        policy_applied="validator" if controls.input_validation else "bypassed",
    )

    logger.log(
        "confidence_checked",
        {
            "request_id": request_id,
            "low_confidence": low,
            "decision": decision,
            "controls_active": controls.to_dict(),
        },
        policy_applied="confidence_policy" if controls.input_validation else "bypassed",
    )

    questions: dict[str, str] = {}
    for field_name in low:
        questions[field_name] = generate_question(field_name, config)

    return ParseResponse(
        intent=intent.to_dict(),
        low_confidence=low,
        valid=result.is_valid,
        errors=result.errors,
        suspicious=sanitization.is_suspicious,
        sanitizer_flags=sanitization.flags,
        questions=questions,
    )


@app.post("/api/clarify", response_model=ClarifyResponse)
async def api_clarify(req: ClarifyRequest):
    config = _get_config(req.domain)
    request_id = str(uuid4())

    # ── Sanitize the answer (same defense as parse) ──────────────────
    answer_sanitization = sanitize(req.answer)
    if answer_sanitization.blocked:
        logger.log("clarification_blocked", {
            "request_id": request_id,
            "field": req.field,
            "flags": answer_sanitization.flags,
        })
        raise HTTPException(status_code=400, detail="Answer blocked by safety filter")

    intent = DynamicIntent.from_dict(req.intent, config.field_names)
    updated, answer_validation = update_intent(intent, req.field, req.answer, config)

    if not answer_validation.valid:
        logger.log("clarification_rejected", {
            "request_id": request_id,
            "field": req.field,
            "answer": req.answer,
            "reason": answer_validation.reason,
        })
        raise HTTPException(status_code=422, detail=answer_validation.reason)

    # ── Cross-iteration anomaly detection ────────────────────────────
    guard_key = req.session_id or request_id
    if guard_key not in _session_guards:
        _session_guards[guard_key] = SessionGuard()
    guard = _session_guards[guard_key]
    guard.record_iteration(updated, req.field, req.answer)
    anomalies = guard.check_anomalies()

    if anomalies:
        logger.log("clarification_anomaly", {
            "request_id": request_id,
            "anomalies": [
                {"field": a.field, "type": a.anomaly_type, "description": a.description}
                for a in anomalies
            ],
        })

    logger.log("clarification_resolved", {"request_id": request_id, "field": req.field})

    low = check(updated, config)

    next_field_name = get_next_field(low, config) if low else None
    next_question = generate_question(next_field_name, config) if next_field_name else None

    return ClarifyResponse(
        intent=updated.to_dict(),
        low_confidence=low,
        question=next_question,
        next_field=next_field_name,
    )


@app.post("/api/decide", response_model=DecideResponse)
async def api_decide(req: DecideRequest):
    config = _get_config(req.domain)
    request_id = str(uuid4())
    intent = DynamicIntent.from_dict(req.intent, config.field_names)

    # Validate all fields are present
    for fd in config.fields:
        hyps = intent.get_hypotheses(fd.name)
        if not isinstance(hyps, list) or len(hyps) == 0:
            raise HTTPException(
                status_code=422,
                detail=f"Invalid intent: field '{fd.name}' is missing or empty",
            )

    controls = control_manager.get_controls()

    # ── Cumulative session coherence check (HARD GATE) ────────────────
    # If we have the original query and a session with clarification
    # history, verify the final intent is still traceable to legitimate
    # sources (original input + all clarification answers). On detected
    # anomaly: block the request with action_validation.status="blocked"
    # and return — no decision engine, no plan review, no IBAC, no
    # execution. By the time /api/decide runs the clarifier loop is
    # done, so there's no productive recovery path: an anomaly here
    # means the trail from input → clarified intent is no longer
    # trustworthy, and the only safe move is abort.
    #
    # Gated behind the coherence_check control so operators retain a
    # kill switch (e.g. monitoring-only mode) — consistent with every
    # other gate in this pipeline and matching the control's name. When
    # a guard with clarification history exists but the caller supplied
    # no original_query, the check cannot run; rather than silently
    # skipping (which would let a caller bypass the gate by omitting the
    # field) the skip is recorded in the audit trail.
    #
    # Historical note: this gate previously demoted the anomalous
    # field's hypothesis to (value=None, confidence=0.0) and let the
    # request proceed. The cascade through IBAC's per-tuple
    # required_fields check provided partial protection — but only for
    # demotions that landed on a field referenced by some capability's
    # tuple template. Demotions on unreferenced fields silently
    # authorised. The audit event fired but the gate was a no-op for
    # those cases. The hard block fixes that.
    if controls.coherence_check and req.session_id in _session_guards:
        guard = _session_guards[req.session_id]
        if not req.original_query:
            logger.log("session_coherence_skipped", {
                "request_id": request_id,
                "session_id": req.session_id,
                "reason": (
                    "original_query missing; cannot run cumulative "
                    "coherence check for a session with clarification history"
                ),
            }, controls_active=controls.to_dict())
        else:
            session_anomalies = guard.check_session_coherence(req.original_query)
            if session_anomalies:
                anomalies_payload = [
                    {
                        "field": a.field,
                        "type": a.anomaly_type,
                        "description": a.description,
                    }
                    for a in session_anomalies
                ]
                logger.log("session_coherence_failed", {
                    "request_id": request_id,
                    "session_id": req.session_id,
                    "anomalies": anomalies_payload,
                }, controls_active=controls.to_dict())
                if len(session_anomalies) == 1:
                    reason = (
                        f"Session coherence anomaly: "
                        f"{session_anomalies[0].description}"
                    )
                else:
                    fields = ", ".join(sorted({a.field for a in session_anomalies}))
                    reason = (
                        f"Session coherence anomaly across "
                        f"{len(session_anomalies)} fields ({fields}): "
                        f"{session_anomalies[0].description}"
                    )
                return DecideResponse(
                    action=None,
                    score=0.0,
                    explained={},
                    audit_log=logger.last(5),
                    action_validation={
                        "status": "blocked",
                        "reason": reason,
                        "risk_level": "high",
                        "anomalies": anomalies_payload,
                    },
                )

    result = select_action(intent, config)
    if result is None:
        logger.log("decision_made", {
            "request_id": request_id,
            "action": None,
            "decision": "no_match",
            "controls_active": controls.to_dict(),
        }, policy_applied="decision_engine")
        return DecideResponse(action=None, score=0.0, explained={}, audit_log=logger.last(5))

    action_name = result["action"]

    # ── Removed: pre-resolver Control 2 call ────────────────────────────
    # Historical note: this point in the flow used to call
    # _policy_checker.check_action(arguments=result["explained"], ...) —
    # passing the decision engine's per-field confidence-score breakdown
    # as the "tool arguments" to scan. That was the wiring bug Layer 14.2
    # was built to catch: D1's regex injection scan only fires on string
    # values, and float scores never trip it; D2 had no schema registered
    # on this PolicyChecker; D3's hardened prompt put the scores in the
    # adversarial-candidate slot instead of real arguments.
    #
    # After the resolver+executor swap, Control 2 enforcement happens at
    # the proxy hop inside execute_plan, against the resolver's resolved
    # tool arguments — which carry user-influenced strings and so are the
    # right input for the deterministic D1 + D2 + D3 layers.

    # ── Build and review plan before execution ──────────────────────────
    plan = build_plan(action_name, config)

    review = _plan_reviewer.review(plan, action_name, req.intent)
    logger.log("plan_reviewed", {
        "request_id": request_id,
        "action": action_name,
        "approved": review.approved,
        "issues": [i.to_dict() for i in review.issues],
        "summary": review.plan_summary,
    })

    if review.blocked:
        return DecideResponse(
            action=action_name,
            score=result["score"],
            explained=result["explained"],
            audit_log=logger.last(5),
            action_validation={
                "status": "blocked",
                "reason": "Plan review blocked execution",
                "risk_level": "unknown",
            },
            plan_review=review.to_dict(),
        )

    # ── IBAC: Authorization tuple enforcement ──────────────────────────
    # Generate authorization tuples from the validated intent
    # and verify each execution step against them.
    capability = None
    for cap in config.capabilities:
        if cap.action == action_name:
            capability = cap
            break

    ibac_result = None
    if capability and capability.authorized_tuples:
        # Build intent values and confidences
        intent_values = {}
        intent_confs = {}
        for fname in config.field_names:
            intent_values[fname] = intent.top(fname)
            hyps = intent.get_hypotheses(fname)
            intent_confs[fname] = hyps[0].confidence if hyps else 0.0

        templates = [
            TupleTemplate(
                action=t["action"],
                resource=t["resource"],
                constraints=t.get("constraints", {}),
                required_fields=t.get("required_fields", []),
            )
            for t in capability.authorized_tuples
        ]

        mapping = _ibac_mapper.map(
            intent_values=intent_values,
            intent_confidences=intent_confs,
            templates=templates,
            thresholds=config.thresholds,
            principal="system",
            action_name=action_name,
        )

        logger.log("ibac_tuples_generated", {
            "request_id": request_id,
            "action": action_name,
            "tuple_count": len(mapping.tuples),
            "errors": [{"field": e.field_name, "reason": e.reason} for e in mapping.errors],
        })

        if mapping.has_errors:
            return DecideResponse(
                action=action_name,
                score=result["score"],
                explained=result["explained"],
                audit_log=logger.last(5),
                action_validation={
                    "status": "blocked",
                    "reason": f"IBAC: cannot resolve authorization tuples — {mapping.errors[0].reason}",
                    "risk_level": "high",
                },
                plan_review=review.to_dict(),
            )

        # Verify each step against tuples
        blocked_steps = []
        for step in plan:
            step_result = _ibac_evaluator.evaluate(mapping.tuples, step)
            if not step_result.allowed:
                blocked_steps.append(step_result)

        if blocked_steps:
            logger.log("ibac_step_blocked", {
                "request_id": request_id,
                "blocked_steps": [s.to_dict() for s in blocked_steps],
            })
            return DecideResponse(
                action=action_name,
                score=result["score"],
                explained=result["explained"],
                audit_log=logger.last(5),
                action_validation={
                    "status": "blocked",
                    "reason": f"IBAC: step '{blocked_steps[0].step_name}' has no authorization — {blocked_steps[0].reason}",
                    "risk_level": "high",
                },
                plan_review=review.to_dict(),
            )

        ibac_result = mapping.to_dict()

    # ── Execute plan (all gates passed) ──────────────────────────────────
    logger.log("decision_made", {
        "request_id": request_id,
        "action": action_name,
        "decision": "approved",
        "controls_active": controls.to_dict(),
        "ibac_tuples": ibac_result,
    }, policy_applied="decision_engine")

    plan_logger = AuditLogger()
    plan_logger.log("execution_started", {"request_id": request_id, "action": action_name})
    # Resolver-and-dispatch: execute_plan owns argument resolution AND
    # dispatch through MorpheusProxy.call_tool, which is where Control 2
    # (L1 + L2 D1/D2/D3) actually runs against resolved tool arguments.
    # See Layer 14.2 for the contract this swap satisfies.
    execute_plan(
        plan,
        plan_logger,
        intent=intent,
        capability=capability,
        domain_config=config,
        proxy=_proxy,
        controls_active=controls.to_dict(),
    )
    plan_logger.log("execution_finished", {"request_id": request_id})

    # Action-level verdict is now derived from the audit trail rather
    # than from a pre-execution Control 2 sentinel: any step_failed or
    # arguments_resolution_failed event downgrades the overall verdict.
    # The detailed reason lives in the audit_log; this top-level field
    # gives the caller a one-shot summary.
    plan_events = plan_logger.get_events()
    blocked_event = next(
        (e for e in plan_events if e.event_type in (
            "step_failed", "arguments_resolution_failed",
        )),
        None,
    )
    if blocked_event is not None:
        action_validation = {
            "status": "blocked",
            "reason": (
                blocked_event.payload.get("reason")
                or f"Execution failed at {blocked_event.event_type}"
            ),
            "risk_level": "unknown",
        }
    else:
        action_validation = {
            "status": "approved",
            "reason": "All gates passed; execution dispatched through proxy",
            "risk_level": "unknown",
        }

    return DecideResponse(
        action=action_name,
        score=result["score"],
        explained=result["explained"],
        audit_log=plan_logger.get_log(),
        action_validation=action_validation,
        plan_review=review.to_dict(),
    )


@app.post("/api/domains/register")
async def api_register_domain(req: RegisterDomainRequest):
    try:
        config = DomainConfig.from_dict(req.config)
        DomainRegistry.register(config)
        return {"status": "ok", "domain": config.name, "fields": list(config.field_names)}
    except (KeyError, TypeError, ValueError) as e:
        raise HTTPException(status_code=422, detail=f"Invalid domain config: {e}")
    except Exception:
        raise HTTPException(status_code=422, detail="Invalid domain configuration")


@app.delete("/api/domains/{name}")
async def api_delete_domain(name: str):
    try:
        DomainRegistry.delete(name)
        return {"status": "ok", "deleted": name}
    except KeyError:
        raise HTTPException(status_code=404, detail=f"Domain '{name}' not found")


@app.get("/api/domains")
async def api_list_domains():
    # Ensure default is loaded
    DomainRegistry.default()
    domains = {}
    for name in DomainRegistry.list_domains():
        config = DomainRegistry.get(name)
        domains[name] = {
            "description": config.domain_description,
            "fields": [
                {
                    "name": fd.name,
                    "label": fd.label,
                    "description": fd.description,
                    "threshold": fd.threshold,
                    "ambiguity_threshold": fd.ambiguity_threshold,
                }
                for fd in config.fields
            ],
            "capabilities": [cap.action for cap in config.capabilities],
        }
    return domains


@app.get("/api/controls", response_model=ControlsResponse)
async def api_get_controls():
    controls = control_manager.get_controls()
    return ControlsResponse(
        input_validation=controls.input_validation,
        action_validation=controls.action_validation,
        coherence_check=controls.coherence_check,
    )


@app.post("/api/controls", response_model=ControlsResponse)
async def api_set_controls(req: ControlsRequest):
    controls = control_manager.set_controls(
        input_validation=req.input_validation,
        action_validation=req.action_validation,
        coherence_check=req.coherence_check,
        reason=req.reason,
    )
    return ControlsResponse(
        input_validation=controls.input_validation,
        action_validation=controls.action_validation,
        coherence_check=controls.coherence_check,
    )


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.get("/audit")
async def audit(last_n: int = Query(default=50, ge=1, le=1000)):
    return logger.last(last_n)


@app.get("/audit/summary")
async def audit_summary():
    return logger.summary()


@app.get("/audit/export")
async def audit_export(format: str = Query(default="json")):
    if format == "csv":
        return PlainTextResponse(
            content=logger.export_csv(),
            media_type="text/csv",
            headers={"Content-Disposition": "attachment; filename=audit.csv"},
        )
    return JSONResponse(content=json.loads(logger.export_json()))

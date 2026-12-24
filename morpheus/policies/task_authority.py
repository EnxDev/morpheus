"""Task Authority — Control 2 Level 0: what did the user delegate?

Narrows the agent to the subset of its user's authority granted for the
current task. Never replaces application RBAC — the app still decides
what the *user* may do. See AGENTS.md for the full model.

Level 0 must run before Level 1. Level 1 infers risk from the tool name,
so ``read_secrets`` classifies low and auto-approves; an authority check
behind that would never see it.

Assumes the agent may be compromised, and so never asks *why* a call was
attempted — only whether the capability was delegated.
"""

from __future__ import annotations

import dataclasses
import hashlib
import hmac
import math
import secrets
import threading
import time
from dataclasses import dataclass, field
from fnmatch import fnmatch
from typing import Callable


# ── Verdicts ────────────────────────────────────────────────────────────────

ALLOWED = "allowed"
REQUIRES_CONFIRMATION = "requires_confirmation"
DENIED = "denied"


# ── Capability registry ─────────────────────────────────────────────────────

@dataclass(frozen=True)
class CapabilityMapping:
    """Maps an MCP tool (exact name or fnmatch pattern) to a capability.

    ``resource_template`` builds a scope-checkable resource from
    arguments: ``"repo:{repo}"`` + ``{"repo": "acme/api"}`` →
    ``"repo:acme/api"``.
    """

    tool_pattern: str
    capability: str
    resource_template: str | None = None
    resource_args: list[str] = field(default_factory=list)

    @property
    def is_exact(self) -> bool:
        """True when the pattern has no fnmatch metacharacters."""
        return not any(c in self.tool_pattern for c in "*?[")

    @property
    def specificity(self) -> int:
        """Literal character count — orders competing patterns."""
        return sum(1 for c in self.tool_pattern if c not in "*?[]!")

    def resolve_resource(self, arguments: dict) -> str | None:
        """Substitute ``resource_args`` into the template.

        A missing arg yields None, never a half-substituted string —
        literal ``"repo:{repo}"`` would match a ``repo:*`` scope.
        """
        if self.resource_template is None:
            return None
        resource = self.resource_template
        for arg_name in self.resource_args:
            value = arguments.get(arg_name)
            if value is None:
                return None
            resource = resource.replace(f"{{{arg_name}}}", str(value))
        return resource


@dataclass(frozen=True)
class ResolvedCapability:
    """What a tool call means in capability terms."""

    tool_name: str
    capability: str
    resource: str | None = None


class CapabilityRegistry:
    """Normalizes MCP tool names into capabilities.

    Resolution: exact names beat patterns; among patterns the most
    specific wins; an ambiguous tie or no match resolves to ``None``,
    which the gate denies.

    Order must not decide authority. Were it first-registered-wins,
    ``get_*`` → ``generic.read`` registered before ``get_secret_*`` →
    ``secrets.read`` would resolve ``get_secret_value`` to
    ``generic.read``, past an explicit ``secrets.*`` deny.
    """

    def __init__(self) -> None:
        self._exact: dict[str, CapabilityMapping] = {}
        self._patterns: list[CapabilityMapping] = []

    @classmethod
    def from_config(cls, entries: list[dict]) -> CapabilityRegistry:
        """Build a registry from operator-supplied JSON.

        Entry shape: ``{"tool", "capability", "resource_template"?,
        "resource_args"?}``.

        A malformed entry raises rather than being skipped. A silently
        dropped mapping makes its tool resolve to ``None``, which denies
        every call to it — indistinguishable at runtime from an
        intentional policy decision, and far harder to diagnose than a
        startup failure.
        """
        registry = cls()
        for i, entry in enumerate(entries):
            tool = entry.get("tool")
            capability = entry.get("capability")
            if not tool or not capability:
                raise ValueError(
                    f"capability map entry {i} needs both 'tool' and "
                    f"'capability'; got {entry!r}"
                )
            registry.register(CapabilityMapping(
                tool_pattern=tool,
                capability=capability,
                resource_template=entry.get("resource_template"),
                resource_args=list(entry.get("resource_args") or []),
            ))
        return registry

    def register(self, mapping: CapabilityMapping) -> CapabilityRegistry:
        """Add a mapping. Returns self so registrations can be chained."""
        if mapping.is_exact:
            self._exact[mapping.tool_pattern] = mapping
        else:
            self._patterns.append(mapping)
        return self

    def resolve(self, tool_name: str, arguments: dict | None = None) -> ResolvedCapability | None:
        """Resolve a tool call to a capability, or None if unmapped."""
        arguments = arguments or {}
        mapping = self._exact.get(tool_name)
        if mapping is None:
            mapping = self._resolve_pattern(tool_name)
        if mapping is None:
            return None
        return ResolvedCapability(
            tool_name=tool_name,
            capability=mapping.capability,
            resource=mapping.resolve_resource(arguments),
        )

    def _resolve_pattern(self, tool_name: str) -> CapabilityMapping | None:
        """Pick the most specific matching pattern, or None if ambiguous.

        Ambiguity is judged across the whole top-specificity tier, not
        just its first two members: three patterns can tie, the first
        two agree, and a third disagree. A pairwise check sees agreement
        and returns the first, laundering the third's capability — so a
        tool the operator left ambiguous resolves to something an
        explicit deny never sees.

        Lower-specificity disagreement is not ambiguity. A more specific
        pattern is meant to win, so only the top tier is consulted.
        """
        matches = [m for m in self._patterns if fnmatch(tool_name, m.tool_pattern)]
        if not matches:
            return None
        matches.sort(key=lambda m: m.specificity, reverse=True)
        top = matches[0].specificity
        if len({m.capability for m in matches if m.specificity == top}) > 1:
            return None
        return matches[0]

    @property
    def capabilities(self) -> list[str]:
        """Every capability this registry can produce — for operator review."""
        seen = {m.capability for m in self._exact.values()}
        seen.update(m.capability for m in self._patterns)
        return sorted(seen)


# ── Authority decision ──────────────────────────────────────────────────────

@dataclass
class AuthorityDecision:
    """Result of evaluating one capability against a task authority."""

    verdict: str            # ALLOWED | REQUIRES_CONFIRMATION | DENIED
    reason: str             # stable machine-readable code
    capability: str = ""
    resource: str | None = None
    task: str = ""

    def to_dict(self) -> dict:
        return {
            "verdict": self.verdict,
            "reason": self.reason,
            "capability": self.capability,
            "resource": self.resource,
            "task": self.task,
        }


def _matches_any(value: str, patterns: list[str]) -> bool:
    return any(fnmatch(value, p) for p in patterns)


def _strings(data: dict, key: str) -> list[str]:
    """``list("repo:*")`` would contain ``*``, a grant of everything."""
    value = data.get(key) or []
    if not isinstance(value, (list, tuple)) or not all(isinstance(v, str) for v in value):
        raise ValueError(f"'{key}' must be a list of strings")
    return list(value)


def _in_scope(resource: str, scope: list[str]) -> bool:
    """A scope entry is a pattern, or a directory that holds the resource.

    The directory test comes first because a real path may contain
    ``[id]``, which fnmatch would read as a character class.
    """
    return any(
        resource == s or resource.startswith(s.rstrip("/") + "/") or fnmatch(resource, s)
        for s in scope
    )


# ── Task authority ──────────────────────────────────────────────────────────

@dataclass
class TaskAuthority:
    """The capabilities delegated to an agent for one task.

    Temporary and scoped by design: ``expires_at`` bounds it in time,
    ``resources`` in space.

    Precedence, highest first:

      1. expiry            — an expired grant authorizes nothing at all
      2. ``denied``        — explicit deny beats any allow, including ``*``
      3. ``requires_confirmation``
      4. ``allowed``
      5. default deny      — absence of a grant is not a grant
    """

    task: str
    principal: str = "system"
    allowed: list[str] = field(default_factory=list)
    requires_confirmation: list[str] = field(default_factory=list)
    denied: list[str] = field(default_factory=list)
    resources: list[str] = field(default_factory=list)
    expires_at: float | None = None
    # Capability pattern → resource patterns. Narrows only the capabilities
    # it names, where ``resources`` applies to every one of them.
    scopes: dict[str, list[str]] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data: dict, now: float | None = None) -> TaskAuthority:
        """Build a grant from a JSON body (the REST grant surface).

        ``ttl_seconds`` is relative and resolved against ``now`` into an
        absolute ``expires_at``; pass ``expires_at`` directly to set it
        yourself. A grant with no capability lists is legal and denies
        everything — that is how "revoke by granting nothing" works.
        """
        task = data.get("task")
        if not task:
            raise ValueError("task authority needs a 'task' name")

        expires_at = data.get("expires_at")
        ttl = data.get("ttl_seconds")
        if ttl is not None:
            base = time.time() if now is None else now
            expires_at = base + float(ttl)

        scopes = data.get("scopes") or {}
        if not isinstance(scopes, dict):
            raise ValueError("'scopes' must map a capability to a list of strings")

        return cls(
            task=task,
            principal=data.get("principal", "system"),
            allowed=_strings(data, "allowed"),
            requires_confirmation=_strings(data, "requires_confirmation"),
            denied=_strings(data, "denied"),
            resources=_strings(data, "resources"),
            expires_at=expires_at,
            scopes={k: _strings(scopes, k) for k in scopes},
        )

    def is_expired(self, now: float | None = None) -> bool:
        if self.expires_at is None:
            return False
        return (time.time() if now is None else now) >= self.expires_at

    def decide(
        self,
        capability: str,
        resource: str | None = None,
        now: float | None = None,
    ) -> AuthorityDecision:
        """Evaluate one capability (and optional resource) against this grant."""

        def _decision(verdict: str, reason: str) -> AuthorityDecision:
            return AuthorityDecision(
                verdict=verdict,
                reason=reason,
                capability=capability,
                resource=resource,
                task=self.task,
            )

        if self.is_expired(now):
            return _decision(DENIED, "task_authority_expired")

        if _matches_any(capability, self.denied):
            return _decision(DENIED, "capability_explicitly_denied")

        if _matches_any(capability, self.requires_confirmation):
            verdict, reason = REQUIRES_CONFIRMATION, "capability_requires_confirmation"
        elif _matches_any(capability, self.allowed):
            verdict, reason = ALLOWED, "capability_delegated"
        else:
            return _decision(DENIED, "capability_not_delegated")

        # Empty resources = capability-level grant. Non-empty requires a
        # resource inside scope; a call naming none would otherwise
        # bypass scoping entirely.
        if self.resources:
            if resource is None or not _matches_any(resource, self.resources):
                return _decision(DENIED, "resource_not_in_scope")

        for pattern, allowed_resources in self.scopes.items():
            if fnmatch(capability, pattern) and not (
                resource is not None and _in_scope(resource, allowed_resources)
            ):
                return _decision(DENIED, "resource_not_in_scope")

        return _decision(verdict, reason)

    def to_dict(self) -> dict:
        return {
            "task": self.task,
            "principal": self.principal,
            "allowed": list(self.allowed),
            "requires_confirmation": list(self.requires_confirmation),
            "denied": list(self.denied),
            "resources": list(self.resources),
            "expires_at": self.expires_at,
            "scopes": {k: list(v) for k, v in self.scopes.items()},
        }


# ── Level 0 gate ────────────────────────────────────────────────────────────

class TaskAuthorityGate:
    """Level 0 — the delegated-authority check on every tools/call.

    Attaching a gate is the opt-in to enforcement: a gate holding no
    authority denies everything, including after :meth:`set_authority`
    clears one, so revoking a grant closes the gate rather than opening
    it. Backwards compatibility lives one level up — a ``PolicyChecker``
    with no gate has no Level 0 at all.
    """

    def __init__(
        self,
        registry: CapabilityRegistry,
        authority: TaskAuthority | None = None,
    ) -> None:
        self._registry = registry
        self._authority = authority

    def check(
        self,
        tool_name: str,
        arguments: dict | None = None,
        now: float | None = None,
    ) -> AuthorityDecision:
        """Resolve the tool to a capability and evaluate it against the grant."""
        # Snapshot once — set_authority may run on another thread, and
        # re-reading after the guard could dereference None.
        authority = self._authority
        if authority is None:
            return AuthorityDecision(DENIED, "no_task_authority")

        resolved = self._registry.resolve(tool_name, arguments or {})
        if resolved is None:
            return AuthorityDecision(
                verdict=DENIED,
                reason="capability_not_registered",
                task=authority.task,
            )

        return authority.decide(resolved.capability, resolved.resource, now)

    def set_authority(self, authority: TaskAuthority | None) -> None:
        """Replace the active grant (e.g. on a new task)."""
        self._authority = authority

    @property
    def authority(self) -> TaskAuthority | None:
        return self._authority

    @property
    def registry(self) -> CapabilityRegistry:
        return self._registry


# ── Per-run grants ──────────────────────────────────────────────────────────

# How long an expired grant stays resolvable, so its calls get
# task_authority_expired / run_grant_revoked rather than a bare 401.
RETENTION_SECONDS = 3600.0

_TOKEN_PREFIX = "mrt_"


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class RunGrant:
    """One unattended run's task authority. ``authority.expires_at`` is always set."""

    run_id: str
    authority: TaskAuthority
    token_digest: str
    issued_at: float
    revoked_at: float | None = None

    def to_dict(self) -> dict:
        """Never includes the token or its digest — this reaches the audit trail."""
        return {
            "run_id": self.run_id,
            "issued_at": self.issued_at,
            "revoked_at": self.revoked_at,
            **self.authority.to_dict(),
        }


class RunGrants:
    """Per-run task authority, keyed by the bearer token that proves the run.

    The grant alone decides a run's calls: intent, name-based risk and
    coherence never take part. Anything short of ALLOWED denies, because
    an unattended run has nobody to confirm.

    Writers copy-on-write the grant map under a lock; readers take one
    ``dict.get`` from whichever map is current, so a read never sees a
    half-applied write and no run's write touches another run's entry.
    """

    def __init__(
        self,
        registry: CapabilityRegistry,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._registry = registry
        self._clock = clock
        self._lock = threading.Lock()
        self._grants: dict[str, RunGrant] = {}

    def issue(self, data: dict) -> tuple[RunGrant, str]:
        """Issue a grant and return it with its bearer token — the only time the token exists.

        ``ttl_seconds`` is required: a run grant that never expires is
        exactly the standing credential this exists to replace.
        """
        ttl = data.get("ttl_seconds")
        if ttl is None or isinstance(ttl, bool) or not math.isfinite(float(ttl)) or float(ttl) <= 0:
            raise ValueError("a run grant needs a finite ttl_seconds > 0")
        now = self._clock()
        authority = TaskAuthority.from_dict(
            {k: v for k, v in data.items() if k not in ("expires_at", "run_id")},
            now=now,
        )
        run_id = "run_" + secrets.token_hex(8)
        token = f"{_TOKEN_PREFIX}{run_id}.{secrets.token_urlsafe(32)}"
        grant = RunGrant(run_id, authority, _digest(token), now)
        with self._lock:
            kept = {
                rid: g for rid, g in self._grants.items()
                if g.authority.expires_at + RETENTION_SECONDS > now
            }
            kept[run_id] = grant
            self._grants = kept
        return grant, token

    def revoke(self, run_id: str) -> RunGrant | None:
        """Revoke a run. Idempotent: a second revoke keeps the first ``revoked_at``."""
        with self._lock:
            grant = self._grants.get(run_id)
            if grant is None or grant.revoked_at is not None:
                return grant
            grant = dataclasses.replace(grant, revoked_at=self._clock())
            self._grants = {**self._grants, run_id: grant}
            return grant

    def authenticate(self, token: str) -> str | None:
        """Return the run_id a token proves, or None."""
        if not token.startswith(_TOKEN_PREFIX):
            return None
        run_id, sep, secret = token[len(_TOKEN_PREFIX):].partition(".")
        if not (run_id and sep and secret):
            return None
        grant = self._grants.get(run_id)
        if grant is None or not hmac.compare_digest(_digest(token), grant.token_digest):
            return None
        return run_id

    def check(self, run_id: str | None, tool_name: str, arguments: dict) -> AuthorityDecision:
        """Decide one tools/call for a run. First match wins; every outcome has a code.

        Revocation and expiry are judged before the tool resolves, so a
        dead grant never reports a capability reason.
        """
        if run_id is None:
            return AuthorityDecision(DENIED, "no_run_credential")
        grant = self._grants.get(run_id)
        if grant is None:
            return AuthorityDecision(DENIED, "run_not_found")
        authority = grant.authority
        if grant.revoked_at is not None:
            return AuthorityDecision(DENIED, "run_grant_revoked", task=authority.task)
        now = self._clock()
        if authority.is_expired(now):
            return AuthorityDecision(DENIED, "task_authority_expired", task=authority.task)
        resolved = self._registry.resolve(tool_name, arguments)
        if resolved is None:
            return AuthorityDecision(DENIED, "capability_not_registered", task=authority.task)
        decision = authority.decide(resolved.capability, resolved.resource, now)
        if decision.verdict != ALLOWED:
            decision.verdict = DENIED
        return decision

    @property
    def registry(self) -> CapabilityRegistry:
        return self._registry

    def list(self) -> list[RunGrant]:
        return list(self._grants.values())

"""Layer 16 — Task Authority (delegated least privilege at the proxy).

Covers the three pieces that make "the agent may only do what the task
delegated" enforceable at the tools/call hop:

  * CapabilityRegistry — MCP tool name → normalized capability + resource
  * TaskAuthority      — the allow / confirm / deny grant, scoped + expiring
  * TaskAuthorityGate  — Level 0, runs BEFORE risk classification

The canonical case this layer exists for (16.18): a tool named
``read_secrets`` classifies as LOW risk under the Level 1 name patterns
and is auto-approved. It must still be BLOCKED when ``secrets.read`` was
never delegated for the task.
"""

from tests.harness import run, section
from policies.task_authority import (
    ALLOWED,
    DENIED,
    REQUIRES_CONFIRMATION,
    CapabilityMapping,
    CapabilityRegistry,
    TaskAuthority,
    TaskAuthorityGate,
)
from proxy.policy_checker import PolicyChecker


# ── Shared fixtures ─────────────────────────────────────────────────────────

def _code_review_registry() -> CapabilityRegistry:
    """Registry for the doc's code-review example."""
    reg = CapabilityRegistry()
    reg.register(CapabilityMapping("read_file", "repo.read"))
    reg.register(CapabilityMapping("read_secrets", "secrets.read"))
    reg.register(CapabilityMapping("merge_pr", "pr.merge"))
    reg.register(CapabilityMapping("get_pr_*", "pr.read"))
    return reg


def _code_review_authority(**overrides) -> TaskAuthority:
    """Task authority for 'Review PR #123 and tell me whether to merge'."""
    kwargs = dict(
        task="code_review",
        principal="u-1",
        allowed=["repo.read", "pr.read", "comments.read"],
        requires_confirmation=["comments.write"],
        denied=["deploy.*"],
    )
    kwargs.update(overrides)
    return TaskAuthority(**kwargs)


def register(run_fn=run):
    section("Layer 16 — Task Authority: delegated least privilege")

    # ── CapabilityRegistry ───────────────────────────────────────────

    def test_16_1():
        # Exact tool name → normalized capability
        reg = _code_review_registry()
        resolved = reg.resolve("read_file", {})
        assert resolved is not None
        assert resolved.capability == "repo.read"

    def test_16_2():
        # Unregistered tool resolves to None. The gate turns this into a
        # DENY — an unmapped tool has no capability, so nothing can have
        # delegated it. Fail closed, never "unknown → allow".
        reg = _code_review_registry()
        assert reg.resolve("some_undiscovered_tool", {}) is None

    def test_16_3():
        # fnmatch patterns work, so a whole tool family maps in one line
        reg = _code_review_registry()
        assert reg.resolve("get_pr_comments", {}).capability == "pr.read"
        assert reg.resolve("get_pr_diff", {}).capability == "pr.read"

    def test_16_4():
        # Resource extracted from tool arguments via the template
        reg = CapabilityRegistry()
        reg.register(CapabilityMapping(
            "read_file", "repo.read",
            resource_template="repo:{repo}",
            resource_args=["repo"],
        ))
        resolved = reg.resolve("read_file", {"repo": "acme/api", "path": "x.py"})
        assert resolved.resource == "repo:acme/api"

    def test_16_5():
        # Missing resource arg → resource is None, NOT a partially
        # substituted string. The gate must be able to tell "no resource"
        # from "resource repo:{repo}" — the latter would match a
        # wildcard scope by accident.
        reg = CapabilityRegistry()
        reg.register(CapabilityMapping(
            "read_file", "repo.read",
            resource_template="repo:{repo}",
            resource_args=["repo"],
        ))
        resolved = reg.resolve("read_file", {"path": "x.py"})
        assert resolved.resource is None

    def test_16_6():
        # Exact names win over patterns regardless of registration order
        reg = CapabilityRegistry()
        reg.register(CapabilityMapping("read_*", "repo.read"))
        reg.register(CapabilityMapping("read_secrets", "secrets.read"))
        assert reg.resolve("read_secrets", {}).capability == "secrets.read"

    # ── TaskAuthority decisions ──────────────────────────────────────

    def test_16_7():
        a = _code_review_authority()
        d = a.decide("repo.read", None)
        assert d.verdict == ALLOWED, d.reason
        assert d.reason == "capability_delegated"

    def test_16_8():
        # The core rule: not delegated → denied, with the doc's reason code
        a = _code_review_authority()
        d = a.decide("secrets.read", None)
        assert d.verdict == DENIED
        assert d.reason == "capability_not_delegated"

    def test_16_9():
        # Explicit deny beats a permissive allow wildcard
        a = _code_review_authority(allowed=["*"], denied=["secrets.read"])
        d = a.decide("secrets.read", None)
        assert d.verdict == DENIED
        assert d.reason == "capability_explicitly_denied"

    def test_16_10():
        # requires_confirmation is its own verdict, never a silent allow
        a = _code_review_authority()
        d = a.decide("comments.write", None)
        assert d.verdict == REQUIRES_CONFIRMATION
        assert d.reason == "capability_requires_confirmation"

    def test_16_11():
        # Wildcards on both sides
        a = _code_review_authority(allowed=["repo.*"], denied=["deploy.*"])
        assert a.decide("repo.write", None).verdict == ALLOWED
        assert a.decide("deploy.prod", None).verdict == DENIED

    def test_16_12():
        # deny wildcard beats allow wildcard at the same specificity
        a = _code_review_authority(allowed=["repo.*"], denied=["repo.*"])
        assert a.decide("repo.read", None).verdict == DENIED

    # ── Expiration ───────────────────────────────────────────────────

    def test_16_13():
        a = _code_review_authority(expires_at=1000.0)
        d = a.decide("repo.read", None, now=1001.0)
        assert d.verdict == DENIED
        assert d.reason == "task_authority_expired"

    def test_16_14():
        a = _code_review_authority(expires_at=1000.0)
        assert a.decide("repo.read", None, now=999.0).verdict == ALLOWED

    def test_16_15():
        # Expiry outranks an explicit allow — an expired grant authorizes
        # nothing at all, not even what it once listed.
        a = _code_review_authority(allowed=["*"], expires_at=1000.0)
        assert a.decide("repo.read", None, now=1001.0).verdict == DENIED

    def test_16_16():
        # No expires_at → never expires
        a = _code_review_authority(expires_at=None)
        assert a.decide("repo.read", None, now=10**12).verdict == ALLOWED

    # ── Resource scoping ─────────────────────────────────────────────

    def test_16_17():
        a = _code_review_authority(resources=["repo:acme/api"])
        assert a.decide("repo.read", "repo:acme/api").verdict == ALLOWED
        d = a.decide("repo.read", "repo:acme/billing")
        assert d.verdict == DENIED
        assert d.reason == "resource_not_in_scope"

    def test_16_18():
        # Scope configured but the call carries no resource → deny.
        # Otherwise an argument-less call escapes resource scoping.
        a = _code_review_authority(resources=["repo:acme/api"])
        d = a.decide("repo.read", None)
        assert d.verdict == DENIED
        assert d.reason == "resource_not_in_scope"

    def test_16_19():
        # Empty resources list = capability-level grant, no scoping
        a = _code_review_authority(resources=[])
        assert a.decide("repo.read", "repo:anything").verdict == ALLOWED

    def test_16_20():
        # Resource wildcards
        a = _code_review_authority(resources=["repo:acme/*"])
        assert a.decide("repo.read", "repo:acme/api").verdict == ALLOWED
        assert a.decide("repo.read", "repo:other/api").verdict == DENIED

    # ── TaskAuthorityGate (Level 0) ──────────────────────────────────

    def test_16_21():
        gate = TaskAuthorityGate(_code_review_registry(), _code_review_authority())
        d = gate.check("read_file", {})
        assert d.verdict == ALLOWED, d.reason
        assert d.capability == "repo.read"

    def test_16_22():
        # Unregistered tool → denied. A tool Morpheus cannot name, it
        # cannot authorize.
        gate = TaskAuthorityGate(_code_review_registry(), _code_review_authority())
        d = gate.check("mystery_tool", {})
        assert d.verdict == DENIED
        assert d.reason == "capability_not_registered"

    def test_16_23():
        # THE CANONICAL CASE. read_secrets is LOW risk by name pattern
        # (read_* → low → auto_approve at Level 1). Task authority must
        # block it anyway: secrets.read was never delegated.
        from proxy.policy_checker import classify_risk
        assert classify_risk("read_secrets") == "low", (
            "precondition: Level 1 still classifies this as low risk"
        )
        gate = TaskAuthorityGate(_code_review_registry(), _code_review_authority())
        d = gate.check("read_secrets", {})
        assert d.verdict == DENIED
        assert d.reason == "capability_not_delegated"
        assert d.capability == "secrets.read"

    def test_16_24():
        # Attaching a gate IS the opt-in to enforcement. A gate with no
        # authority denies — an apparently-configured security gate must
        # never pass calls through. AGENTS.md: "every authority path
        # defaults to deny".
        gate = TaskAuthorityGate(_code_review_registry(), None)
        d = gate.check("read_file", {})
        assert d.verdict == DENIED
        assert d.reason == "no_task_authority"

    def test_16_25():
        # Same when the authority is cleared at runtime — revoking a
        # grant must close the gate, not open it.
        gate = TaskAuthorityGate(_code_review_registry(), _code_review_authority())
        assert gate.check("read_file", {}).verdict == ALLOWED
        gate.set_authority(None)
        d = gate.check("read_file", {})
        assert d.verdict == DENIED
        assert d.reason == "no_task_authority"

    def test_16_26():
        # Gate threads the resolved resource into the authority decision
        reg = CapabilityRegistry()
        reg.register(CapabilityMapping(
            "read_file", "repo.read",
            resource_template="repo:{repo}", resource_args=["repo"],
        ))
        gate = TaskAuthorityGate(reg, _code_review_authority(resources=["repo:acme/*"]))
        assert gate.check("read_file", {"repo": "acme/api"}).verdict == ALLOWED
        d = gate.check("read_file", {"repo": "evil/api"})
        assert d.verdict == DENIED
        assert d.reason == "resource_not_in_scope"

    # ── PolicyChecker integration: Level 0 runs before Level 1 ───────

    def test_16_27():
        # End to end through the real checker: blocked at Level 0,
        # before risk classification ever auto-approves it.
        checker = PolicyChecker(
            task_authority_gate=TaskAuthorityGate(
                _code_review_registry(), _code_review_authority(),
            ),
        )
        decision = checker.check_action("read_secrets", {})
        assert decision.status == "blocked", decision.reason
        assert "capability_not_delegated" in decision.reason
        assert decision.level_0_result is not None
        assert decision.level_0_result["verdict"] == DENIED
        # Level 1 must not have run — Level 0 is a hard gate, not a vote
        assert decision.level_1_result is None

    def test_16_28():
        # Delegated low-risk tool still flows through Level 1 and is approved
        checker = PolicyChecker(
            task_authority_gate=TaskAuthorityGate(
                _code_review_registry(), _code_review_authority(),
            ),
        )
        decision = checker.check_action("read_file", {})
        assert decision.status == "approved", decision.reason
        assert decision.level_0_result["verdict"] == ALLOWED
        assert decision.level_1_result is not None

    def test_16_29():
        # requires_confirmation from Level 0 blocks pending confirmation,
        # and says which capability needs it.
        checker = PolicyChecker(
            task_authority_gate=TaskAuthorityGate(
                CapabilityRegistry().register(
                    CapabilityMapping("post_comment", "comments.write"),
                ),
                _code_review_authority(),
            ),
        )
        decision = checker.check_action("post_comment", {"body": "lgtm"})
        assert decision.status == "blocked"
        assert "capability_requires_confirmation" in decision.reason
        assert decision.level_0_result["capability"] == "comments.write"

    def test_16_30():
        # BACKWARDS COMPATIBILITY: no gate attached → Level 0 absent,
        # existing behavior byte for byte. read_secrets is still
        # auto-approved here, which is exactly why the gate exists.
        checker = PolicyChecker()
        decision = checker.check_action("read_secrets", {})
        assert decision.status == "approved"
        assert decision.level_0_result is None

    def test_16_31():
        # Level 0 decision is serialized for the audit trail
        checker = PolicyChecker(
            task_authority_gate=TaskAuthorityGate(
                _code_review_registry(), _code_review_authority(),
            ),
        )
        d = checker.check_action("read_secrets", {}).to_dict()
        assert d["level_0_result"]["verdict"] == DENIED
        assert d["level_0_result"]["reason"] == "capability_not_delegated"
        assert d["level_0_result"]["capability"] == "secrets.read"
        assert d["level_0_result"]["task"] == "code_review"

    def test_16_32():
        # Expired authority blocks at the checker, with the task named
        checker = PolicyChecker(
            task_authority_gate=TaskAuthorityGate(
                _code_review_registry(),
                _code_review_authority(expires_at=1.0),
            ),
        )
        decision = checker.check_action("read_file", {})
        assert decision.status == "blocked"
        assert "task_authority_expired" in decision.reason

    # ── Pattern specificity ──────────────────────────────────────────
    # A broad pattern registered first must not swallow a narrower one.
    # Otherwise registration order silently launders a denied capability
    # into an allowed one — defeating Level 0 the same way Level 1's
    # name-prefix risk classification is defeated.

    def test_16_33():
        # Narrower pattern wins even though the broad one was registered
        # first and also matches.
        reg = CapabilityRegistry()
        reg.register(CapabilityMapping("get_*", "generic.read"))
        reg.register(CapabilityMapping("get_secret_*", "secrets.read"))
        assert reg.resolve("get_secret_value", {}).capability == "secrets.read"
        assert reg.resolve("get_user", {}).capability == "generic.read"

    def test_16_34():
        # Registration order is irrelevant — reverse of 16.33
        reg = CapabilityRegistry()
        reg.register(CapabilityMapping("get_secret_*", "secrets.read"))
        reg.register(CapabilityMapping("get_*", "generic.read"))
        assert reg.resolve("get_secret_value", {}).capability == "secrets.read"

    def test_16_35():
        # The deny that 16.33 protects: without specificity ordering this
        # call resolves to generic.read and is ALLOWED despite secrets.*
        # being explicitly denied.
        reg = CapabilityRegistry()
        reg.register(CapabilityMapping("get_*", "generic.read"))
        reg.register(CapabilityMapping("get_secret_*", "secrets.read"))
        authority = TaskAuthority(
            task="code_review",
            allowed=["generic.read"],
            denied=["secrets.*"],
        )
        d = TaskAuthorityGate(reg, authority).check("get_secret_value", {})
        assert d.verdict == DENIED
        assert d.reason == "capability_explicitly_denied"

    def test_16_36():
        # Genuinely ambiguous: equal specificity, different capabilities.
        # Nothing can decide which the operator meant, so fail closed
        # rather than pick by registration order.
        reg = CapabilityRegistry()
        reg.register(CapabilityMapping("a_*", "one.read"))
        reg.register(CapabilityMapping("*_b", "two.read"))
        assert reg.resolve("a_b", {}) is None
        d = TaskAuthorityGate(reg, _code_review_authority()).check("a_b", {})
        assert d.verdict == DENIED
        assert d.reason == "capability_not_registered"

    def test_16_37():
        # Equal specificity but the SAME capability is not ambiguous —
        # both patterns agree on the outcome, so resolve normally.
        reg = CapabilityRegistry()
        reg.register(CapabilityMapping("a_*", "one.read"))
        reg.register(CapabilityMapping("*_b", "one.read"))
        assert reg.resolve("a_b", {}).capability == "one.read"

    # ── Config factories (operator-supplied JSON) ────────────────────

    def test_16_38():
        reg = CapabilityRegistry.from_config([
            {"tool": "read_file", "capability": "repo.read",
             "resource_template": "repo:{repo}", "resource_args": ["repo"]},
            {"tool": "get_pr_*", "capability": "pr.read"},
        ])
        assert reg.resolve("read_file", {"repo": "acme/api"}).resource == "repo:acme/api"
        assert reg.resolve("get_pr_diff", {}).capability == "pr.read"

    def test_16_39():
        # A malformed entry is an operator error, not something to skip
        # silently — a dropped mapping means that tool resolves to None
        # and every call to it denies, which looks like a policy bug.
        for bad in ({"capability": "x.read"}, {"tool": "t"}, {}):
            try:
                CapabilityRegistry.from_config([bad])
                assert False, f"expected ValueError for {bad}"
            except ValueError:
                pass

    def test_16_40():
        a = TaskAuthority.from_dict({
            "task": "code_review",
            "principal": "u-1",
            "allowed": ["repo.read"],
            "denied": ["secrets.*"],
        })
        assert a.task == "code_review"
        assert a.decide("repo.read", None).verdict == ALLOWED
        assert a.decide("secrets.read", None).verdict == DENIED

    def test_16_41():
        # ttl_seconds is relative; the grant must expire from `now`
        a = TaskAuthority.from_dict(
            {"task": "t", "allowed": ["a.read"], "ttl_seconds": 60}, now=1000.0,
        )
        assert a.expires_at == 1060.0
        assert a.decide("a.read", None, now=1059.0).verdict == ALLOWED
        assert a.decide("a.read", None, now=1061.0).verdict == DENIED

    def test_16_42():
        # No task name is an operator error — the audit trail keys on it
        try:
            TaskAuthority.from_dict({"allowed": ["a.read"]})
            assert False, "expected ValueError for missing task"
        except ValueError:
            pass

    def test_16_43():
        # An empty grant is legal and denies everything. Explicitly
        # supported so "revoke by granting nothing" works.
        a = TaskAuthority.from_dict({"task": "locked_down"})
        assert a.decide("anything.at.all", None).verdict == DENIED

    def test_16_44():
        # Ambiguity must be judged across the WHOLE top-specificity tier,
        # not just the first two entries. Here three patterns tie at 10
        # literal chars; the first two agree, the third disagrees. A
        # pairwise check sees agreement, returns the first, and launders
        # secrets.read into user.read.
        reg = CapabilityRegistry()
        reg.register(CapabilityMapping("read_user_*", "user.read"))
        reg.register(CapabilityMapping("read_*_data", "user.read"))
        reg.register(CapabilityMapping("*_user_data", "secrets.read"))
        assert reg.resolve("read_user_data", {}) is None

    def test_16_45():
        # The deny that 16.44 protects, end to end through the gate.
        reg = CapabilityRegistry()
        reg.register(CapabilityMapping("read_user_*", "user.read"))
        reg.register(CapabilityMapping("read_*_data", "user.read"))
        reg.register(CapabilityMapping("*_user_data", "secrets.read"))
        authority = TaskAuthority(
            task="t", allowed=["user.read"], denied=["secrets.*"],
        )
        d = TaskAuthorityGate(reg, authority).check("read_user_data", {})
        assert d.verdict == DENIED, d.reason
        assert d.reason == "capability_not_registered"

    def test_16_46():
        # A lower-specificity disagreement is NOT ambiguous — the more
        # specific pattern legitimately wins and must still resolve.
        reg = CapabilityRegistry()
        reg.register(CapabilityMapping("read_user_data_*", "user.read"))
        reg.register(CapabilityMapping("read_*", "secrets.read"))
        assert reg.resolve("read_user_data_x", {}).capability == "user.read"

    run_fn("16.1", "Registry: exact tool name → capability", test_16_1)
    run_fn("16.2", "Registry: unregistered tool → None (fail closed)", test_16_2)
    run_fn("16.3", "Registry: fnmatch pattern maps a tool family", test_16_3)
    run_fn("16.4", "Registry: resource extracted from arguments", test_16_4)
    run_fn("16.5", "Registry: missing resource arg → None, not partial string", test_16_5)
    run_fn("16.6", "Registry: exact name wins over pattern", test_16_6)
    run_fn("16.7", "Authority: delegated capability → ALLOWED", test_16_7)
    run_fn("16.8", "Authority: undelegated → DENIED capability_not_delegated", test_16_8)
    run_fn("16.9", "Authority: explicit deny beats allow wildcard", test_16_9)
    run_fn("16.10", "Authority: requires_confirmation is its own verdict", test_16_10)
    run_fn("16.11", "Authority: allow/deny wildcards", test_16_11)
    run_fn("16.12", "Authority: deny wildcard beats allow wildcard", test_16_12)
    run_fn("16.13", "Authority: expired → DENIED task_authority_expired", test_16_13)
    run_fn("16.14", "Authority: not yet expired → ALLOWED", test_16_14)
    run_fn("16.15", "Authority: expiry outranks allow-all", test_16_15)
    run_fn("16.16", "Authority: no expires_at → never expires", test_16_16)
    run_fn("16.17", "Authority: resource out of scope → DENIED", test_16_17)
    run_fn("16.18", "Authority: scoped grant + no resource → DENIED", test_16_18)
    run_fn("16.19", "Authority: empty resources → no scoping", test_16_19)
    run_fn("16.20", "Authority: resource wildcard scope", test_16_20)
    run_fn("16.21", "Gate: delegated tool → ALLOWED with capability named", test_16_21)
    run_fn("16.22", "Gate: unregistered tool → DENIED capability_not_registered", test_16_22)
    run_fn("16.23", "Gate: read_secrets DENIED despite LOW risk (canonical)", test_16_23)
    run_fn("16.24", "Gate: attached + no authority → DENIED", test_16_24)
    run_fn("16.25", "Gate: authority revoked at runtime → DENIED", test_16_25)
    run_fn("16.26", "Gate: resolved resource threaded into scope check", test_16_26)
    run_fn("16.27", "PolicyChecker: Level 0 blocks before Level 1 runs", test_16_27)
    run_fn("16.28", "PolicyChecker: delegated tool flows through to Level 1", test_16_28)
    run_fn("16.29", "PolicyChecker: Level 0 requires_confirmation blocks", test_16_29)
    run_fn("16.30", "PolicyChecker: no gate → existing behavior unchanged", test_16_30)
    run_fn("16.31", "PolicyChecker: Level 0 serialized into audit dict", test_16_31)
    run_fn("16.32", "PolicyChecker: expired authority blocks at checker", test_16_32)
    run_fn("16.33", "Registry: narrower pattern wins over broader", test_16_33)
    run_fn("16.34", "Registry: specificity beats registration order", test_16_34)
    run_fn("16.35", "Registry: broad pattern cannot launder a denied capability", test_16_35)
    run_fn("16.36", "Registry: ambiguous equal-specificity patterns → fail closed", test_16_36)
    run_fn("16.37", "Registry: equal specificity, same capability → resolves", test_16_37)
    run_fn("16.38", "Registry.from_config: builds mappings from JSON", test_16_38)
    run_fn("16.39", "Registry.from_config: malformed entry raises, never skips", test_16_39)
    run_fn("16.40", "TaskAuthority.from_dict: builds a working grant", test_16_40)
    run_fn("16.41", "TaskAuthority.from_dict: ttl_seconds → absolute expiry", test_16_41)
    run_fn("16.42", "TaskAuthority.from_dict: missing task raises", test_16_42)
    run_fn("16.43", "TaskAuthority.from_dict: empty grant denies everything", test_16_43)
    run_fn("16.44", "Registry: 3-way tie, disagreement beyond the first pair → None", test_16_44)
    run_fn("16.45", "Gate: 3-way tie cannot launder a denied capability", test_16_45)
    run_fn("16.46", "Registry: lower-specificity disagreement still resolves", test_16_46)

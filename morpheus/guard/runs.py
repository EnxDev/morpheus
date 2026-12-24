"""Run grants on disk, and the decision and log line for each tool call.

One directory per run: ``grant.json`` (what was delegated) and
``decisions.jsonl`` (every decision). Hooks are separate processes, so the
file system is the only state they share.

The grant alone decides. Every failure to read, decide or record is a
denial: a call that leaves no trace must not run.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import math
import os
import re
import secrets
import tempfile
import time
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from pathlib import Path

from guard.actions import Action, actions_of
from policies.task_authority import ALLOWED, DENIED, REQUIRES_CONFIRMATION, TaskAuthority

HERE = Path(__file__).resolve().parent
PROFILES = HERE / "profiles"
RUN_ID = re.compile(r"run_[0-9a-f]{16}")
_GRANT_KEYS = {"task", "principal", "allowed", "requires_confirmation", "denied", "resources", "scopes"}
# No grant may cover the guard itself
_NEVER = "morpheus.control"


class GrantError(ValueError):
    """The grant cannot be used. ``code`` is the stable reason code."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code


def state_dir() -> Path:
    root = os.environ.get("MORPHEUS_HOME")
    if root:
        return Path(root).absolute()
    base = os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state")
    return Path(base).absolute() / "morpheus"


# ── Profiles ────────────────────────────────────────────────────────────────

def load_profile(name_or_path: str) -> dict:
    """A built-in profile by name, or a JSON file by path."""
    path = PROFILES / f"{name_or_path}.json"
    if "/" in name_or_path or name_or_path.endswith(".json") or not path.exists():
        path = Path(name_or_path).expanduser()
    if not path.exists():
        known = ", ".join(sorted(p.stem for p in PROFILES.glob("*.json")))
        raise GrantError("profile_not_found", f"{name_or_path} (built in: {known})")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise GrantError("profile_invalid", f"{path}: {exc}") from exc
    check_profile(data, str(path))
    return data


def check_profile(data: object, where: str = "profile") -> None:
    """Refuse what would otherwise be ignored: a typo in a grant must not pass as a rule."""
    if not isinstance(data, dict):
        raise GrantError("profile_invalid", f"{where}: not a JSON object")
    unknown = set(data) - _GRANT_KEYS - {"$schema", "_comment"}
    if unknown:
        raise GrantError("profile_invalid", f"{where}: unknown keys {sorted(unknown)}")
    for key in ("allowed", "requires_confirmation", "denied", "resources"):
        value = data.get(key, [])
        if not isinstance(value, list) or not all(isinstance(v, str) and v for v in value):
            raise GrantError("profile_invalid", f"{where}: {key} must be a list of strings")
    scopes = data.get("scopes", {})
    if not isinstance(scopes, dict) or not all(
        isinstance(v, list) and all(isinstance(x, str) and x for x in v) for v in scopes.values()
    ):
        raise GrantError("profile_invalid", f"{where}: scopes must map a capability to a list of strings")


def _place(value: str, cwd: str) -> str:
    """Fill in a scope's places, with links followed as they are for the call itself."""
    for name, path in (("{cwd}", cwd), ("{home}", os.path.expanduser("~")), ("{tmp}", "/tmp")):
        value = value.replace(name, os.path.realpath(path))
    return value


# ── Grants ──────────────────────────────────────────────────────────────────

@dataclass
class Grant:
    run_id: str
    authority: TaskAuthority
    issued_at: float
    cwd: str
    revoked_at: float | None = None
    objective: str = ""
    confirmable: bool = False   # someone can answer a prompt in this run
    labels: dict[str, str] = field(default_factory=dict)

    @property
    def digest(self) -> str:
        """Names the exact policy a decision was made under."""
        body = {k: v for k, v in self.authority.to_dict().items() if k != "expires_at"}
        return hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()[:12]

    def to_dict(self) -> dict:
        return {
            "run_id": self.run_id, "issued_at": self.issued_at, "revoked_at": self.revoked_at,
            "cwd": self.cwd, "objective": self.objective,
            "confirmable": self.confirmable, "labels": self.labels, "digest": self.digest,
            "authority": self.authority.to_dict(),
        }

    def state(self, now: float | None = None) -> str:
        if self.revoked_at is not None:
            return "revoked"
        return "expired" if self.authority.is_expired(now) else "active"


# docs/operations/capabilities.md. A misspelt name would allow or deny nothing.
_KNOWN = """fs.read fs.write fs.delete secrets.read git.commit git.push git.push.force git.discard github.write package.publish
package.install deploy.run auth.login net.fetch net.send net.remote system.admin process.kill agent.launch agent.spawn web.fetch
web.search code.inline shell.run shell.opaque morpheus.control""".split()


def _check_name(option: str, name: str) -> None:
    if not name.startswith(("mcp.", "tool.")) and not any(fnmatchcase(k, name) for k in _KNOWN):
        raise GrantError("unknown_capability", f"{option} {name!r}; see docs/operations/capabilities.md")


def build_authority(profile: dict, cwd: str, ttl_seconds: float | None, *, allow: list[str] | None = None,
                    deny: list[str] | None = None, now: float | None = None) -> TaskAuthority:
    """The profile with its places filled in, plus this run's additions.

    ``allow`` entries may carry a resource: ``git.push=origin/feat-x``.
    """
    data = {k: v for k, v in profile.items() if k in _GRANT_KEYS}
    data["scopes"] = {k: [_place(x, cwd) for x in v] for k, v in (data.get("scopes") or {}).items()}
    data["resources"] = [_place(x, cwd) for x in data.get("resources") or []]
    data["allowed"] = list(data.get("allowed") or [])
    data["denied"] = [*(data.get("denied") or []), *(deny or []), _NEVER]
    data["requires_confirmation"] = list(data.get("requires_confirmation") or [])
    for name in deny or []:
        _check_name("--deny", name)
    for entry in allow or []:
        capability, eq, resource = entry.partition("=")
        if not capability or eq and not resource:
            raise GrantError("profile_invalid", f"--allow {entry!r}")
        _check_name("--allow", capability)
        if eq:
            data["scopes"].setdefault(capability, []).append(_place(resource, cwd))
        elif capability in data["scopes"]:
            del data["scopes"][capability]
        if capability not in data["allowed"]:
            data["allowed"].append(capability)
        data["requires_confirmation"] = [c for c in data["requires_confirmation"] if c != capability]
    data.setdefault("task", "run")
    if ttl_seconds is not None:
        data["ttl_seconds"] = ttl_seconds
    return TaskAuthority.from_dict(data, now=now)


class RunStore:
    def __init__(self, root: Path | None = None) -> None:
        self.root = root or state_dir()

    def dir(self, run_id: str) -> Path:
        if not RUN_ID.fullmatch(run_id or ""):
            raise GrantError("run_not_found", repr(run_id))
        return self.root / "runs" / run_id

    def issue(self, authority: TaskAuthority, cwd: str, **extra) -> Grant:
        ttl_left = (authority.expires_at or 0) - time.time()
        if authority.expires_at is None or not math.isfinite(authority.expires_at) or ttl_left <= 0:
            raise GrantError("ttl_required", "a run grant must expire")
        grant = Grant("run_" + secrets.token_hex(8), authority, time.time(), cwd, **extra)
        path = self.dir(grant.run_id)
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        path.mkdir(parents=True, mode=0o700)
        self._write(grant)
        return grant

    def _write(self, grant: Grant) -> None:
        path = self.dir(grant.run_id)
        fd, tmp = tempfile.mkstemp(dir=path, prefix=".grant")
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(grant.to_dict(), fh, indent=1)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path / "grant.json")

    def load(self, run_id: str) -> Grant:
        path = self.dir(run_id) / "grant.json"
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            raise GrantError("run_not_found", run_id) from None
        except (OSError, ValueError) as exc:
            raise GrantError("grant_unreadable", str(exc)) from exc
        try:
            authority = TaskAuthority.from_dict(raw["authority"])
            if raw["run_id"] != run_id or not isinstance(authority.expires_at, (int, float)):
                raise ValueError("inconsistent grant")
            return Grant(run_id, authority, raw["issued_at"], raw["cwd"], raw["revoked_at"],
                         raw.get("objective", ""), bool(raw.get("confirmable")), raw.get("labels") or {})
        except (KeyError, TypeError, ValueError) as exc:
            raise GrantError("grant_unreadable", str(exc)) from exc

    def revoke(self, run_id: str) -> Grant:
        """Idempotent: the first revocation time is kept."""
        with self._lock(run_id):
            grant = self.load(run_id)
            if grant.revoked_at is None:
                grant.revoked_at = time.time()
                self._write(grant)
            return grant

    def _lock(self, run_id: str):
        path = self.dir(run_id)
        if not path.is_dir():
            raise GrantError("run_not_found", run_id)
        fh = open(path / ".lock", "a")
        fcntl.flock(fh, fcntl.LOCK_EX)
        return fh

    def list(self) -> list[Grant]:
        grants = []
        for path in (self.root / "runs").glob("run_*"):
            try:
                grants.append(self.load(path.name))
            except GrantError:
                continue
        return sorted(grants, key=lambda g: g.issued_at)

    def append(self, run_id: str, record: dict) -> None:
        """One write per line under a lock, so parallel hooks cannot lose or mix entries."""
        line = (json.dumps(record) + "\n").encode()
        fd = os.open(self.dir(run_id) / "decisions.jsonl", os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            if os.write(fd, line) != len(line):
                raise OSError("short write to the decision log")
        finally:
            os.close(fd)

    def decisions(self, run_id: str) -> list[dict]:
        path = self.dir(run_id) / "decisions.jsonl"
        out = []
        if path.exists():
            for line in path.read_text(encoding="utf-8", errors="replace").split("\n"):
                if not line:
                    continue
                try:
                    entry = json.loads(line)
                except ValueError:
                    entry = None
                out.append(entry if isinstance(entry, dict) else {"outcome": "unreadable"})
        return out


# ── Deciding ────────────────────────────────────────────────────────────────

ALLOW, ASK, DENY = "allow", "ask", "deny"


@dataclass
class Decision:
    outcome: str
    reason: str
    actions: list[Action]
    decisive: Action | None = None

    def message(self, run_id: str) -> str:
        """What the agent reads. It names the way forward, so it does not try variants."""
        what = ""
        if self.decisive:
            what = f" {self.decisive.capability}" + (f" on {redact(self.decisive.resource)}" if self.decisive.resource else "")
        if self.outcome == ASK:
            return f"Morpheus: this run needs a person's approval for{what} ({self.reason})."
        return (
            f"Morpheus denied{what or ' this call'} ({self.reason}, {run_id}). It is outside what was delegated to this run. "
            "Do not try another way to do the same thing. Continue with the rest of the task and say in your final "
            "message what was left undone and why."
        )


def judge(authority: TaskAuthority, actions: list[Action], now: float | None = None, confirmable: bool = True) -> Decision:
    """The strictest answer over all actions wins. No side effects: replay uses it too."""
    asked: tuple[Action, str] | None = None
    for action in actions:
        if action.capability == _NEVER:
            return Decision(DENY, "guard_is_protected", actions, action)
        d = authority.decide(action.capability, action.resource, now)
        if d.verdict == REQUIRES_CONFIRMATION and asked is None:
            asked = (action, d.reason)
        elif d.verdict == DENIED:
            return Decision(DENY, d.reason, actions, action)
        elif d.verdict not in (ALLOWED, REQUIRES_CONFIRMATION):
            return Decision(DENY, "unknown_verdict", actions, action)
    if asked:
        if not confirmable:
            return Decision(DENY, "confirmation_unavailable", actions, asked[0])
        return Decision(ASK, asked[1], actions, asked[0])
    return Decision(ALLOW, "capability_delegated", actions)


def resolve(tool: str, tool_input: dict, cwd: str, protected: tuple[str, ...] = (), agent: str = "") -> list[Action]:
    """The call's actions, with links followed where a scope depends on the path."""
    out = []
    for a in actions_of(tool, tool_input, cwd, agent=agent):
        if a.resource and a.capability == "fs.write":
            a = Action(a.capability, os.path.realpath(a.resource))
        elif a.resource and a.capability == "fs.delete":
            # Deleting a link removes the link, not what it points to
            folder, name = os.path.split(a.resource)
            a = Action(a.capability, os.path.join(os.path.realpath(folder), name))
        out.append(a)
        if a.resource and a.capability in ("fs.write", "fs.delete"):
            for root in protected:
                if within(a.resource, root) or a.capability == "fs.delete" and within(root, a.resource):
                    out.append(Action(_NEVER, a.resource))
    return out


def within(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip("/") + "/")


def decide(store: RunStore, run_id: str, call: dict) -> Decision:
    """Decide one live call and record it. Raises nothing: every failure is a denial."""
    started = time.perf_counter()
    grant = None
    actions: list[Action] = []
    try:
        grant = store.load(run_id)
        if grant.revoked_at is not None:
            decision = Decision(DENY, "run_grant_revoked", [])
        elif grant.authority.is_expired():
            decision = Decision(DENY, "task_authority_expired", [])
        else:
            actions = resolve(call["tool"], call["input"], call.get("cwd") or grant.cwd, agent=call.get("agent", ""),
                              protected=(os.path.realpath(store.root), str(HERE), str(HERE.parent / "policies")))
            decision = judge(grant.authority, actions, confirmable=grant.confirmable and call.get("can_ask", False))
    except GrantError as exc:
        decision = Decision(DENY, exc.code, [])
    except Exception as exc:  # a bug here must not become permission
        decision = Decision(DENY, "guard_error", actions)
        call = {**call, "error": f"{type(exc).__name__}: {exc}"[:300]}
    if grant is None:
        return decision
    try:
        store.append(run_id, record(grant, call, decision, started))
    except OSError:
        return Decision(DENY, "audit_unavailable", decision.actions, decision.decisive)
    return decision


# ── Recording ───────────────────────────────────────────────────────────────

# Bounded, because an unbounded name makes one long word take minutes
_NAME = r"[\w-]{0,64}?(?:password|passwd|_pass|passphrase|secret|token|api[_-]?key|access[_-]?key|credentials?(?!\.helper))[\w-]{0,64}"
# Not a variable, a substitution or a placeholder: those name no secret
_VALUE = r"""(?![$<{(]|\s)(?:'[^'\n]*'|"(?!\$)[^"\n]*"|[^\s'";&|]+)"""
_SECRETS = [
    re.compile(r"\b(?:sk|pk|rk)[-_][A-Za-z0-9_-]{16,}"),
    re.compile(r"\bAIza[A-Za-z0-9_-]{30,}"),
    re.compile(r"\b(?:gh[pousr]_|github_pat_|glpat-|xox[abprs]-|npm_|hf_|mrt_|sbp_|re_)[A-Za-z0-9_.-]{12,}"),
    re.compile(r"\bAKIA[A-Z0-9]{16}\b"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]*"),
    re.compile(r"-----BEGIN[^-]*PRIVATE KEY-----.*?(?:-----END[^-]*-----|$)", re.S),
    re.compile(r"(?<=://)[^/\s@'\"$]+(?=@)"),
    re.compile(r"(?i)((?:bearer|basic) )\s*[A-Za-z0-9._~+/=-]{8,}"),
    re.compile(r"(?i)(authorization:\s*(?:\w+\s+)?)[^\s'\"$]{6,}"),
    re.compile(r"(\s(?:-u|--user|--proxy-user)[ =]?[\"']?[\w.@-]+:)[^\s\"'$]+"),
    re.compile(r"(\bsshpass\s+-p\s*|\bmysql(?:dump)?\s(?:[^|;&\n]*\s)?-p)[^\s$]+"),
    # NAME_WITH_TOKEN=value, "apiKey": "value", --password value
    re.compile(rf"(?i)((?<![\w-]){_NAME}[\"']?\s*(?:=|:)\s*){_VALUE}"),
    re.compile(rf"(?i)(--?{_NAME}\s+){_VALUE}"),
]
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u2028\u2029]")
_MAX_TEXT = 600


def redact(text: str) -> str:
    """Remove what looks like a credential. Best effort; see docs/operations/troubleshooting.md."""
    if len(text) > 8 * _MAX_TEXT:
        # Up to a space, so that no half of a credential escapes its pattern
        text = text[:8 * _MAX_TEXT].rpartition(" ")[0] + f" … [{len(text)} chars]"
    for rx in _SECRETS:
        text = rx.sub(lambda m: (m.group(1) if m.lastindex else "") + "[REDACTED]", text)
    return _CONTROL.sub("?", text)


def summary(tool_input: dict) -> str:
    """The part of a call worth reading later. File contents are never kept."""
    for key in ("command", "cmd", "file_path", "filePath", "notebook_path", "url", "path", "input", "patch", "patchText", "pattern", "description"):
        value = tool_input.get(key)
        if value:
            text = value if isinstance(value, str) else json.dumps(value)
            if "*** Begin Patch" in text:
                text = "\n".join(re.findall(r"^\*\*\* .*(?:File|Move to): .*$", text, re.M))
            text = redact(text)
            return text if len(text) <= _MAX_TEXT else text[:_MAX_TEXT] + f"… [{len(text)} chars]"
    return ""


def _clean(action: Action) -> dict:
    return {"capability": action.capability, "resource": redact(action.resource) if action.resource else None}


def record(grant: Grant, call: dict, decision: Decision, started: float) -> dict:
    return {
        "v": 1,
        "decision_id": "dec_" + secrets.token_hex(8),
        "at": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime()) + f".{int(time.time() * 1000) % 1000:03d}Z",
        "run_id": grant.run_id,
        "agent": call.get("agent"),
        "model": call.get("model"),
        "session_id": call.get("session_id"),
        "subagent_id": call.get("subagent_id"),
        "tool_call_id": call.get("tool_call_id"),
        "tool": call.get("tool"),
        "cwd": call.get("cwd") or grant.cwd,
        "summary": summary(call.get("input") or {}),
        "actions": [_clean(a) for a in decision.actions],
        "outcome": decision.outcome,
        "reason": decision.reason,
        "decisive": _clean(decision.decisive) if decision.decisive else None,
        "policy": {"task": grant.authority.task, "digest": grant.digest},
        "latency_ms": round((time.perf_counter() - started) * 1000, 2),
        **({"error": call["error"]} if "error" in call else {}),
    }

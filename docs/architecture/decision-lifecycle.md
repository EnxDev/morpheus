# From a tool call to a verdict

## A decision

```mermaid
sequenceDiagram
  participant A as Agent
  participant H as hook.py
  participant K as Classifier
  participant G as Grant
  participant L as decisions.jsonl
  A->>H: tool call as JSON
  H->>G: load by run id
  alt missing, expired, revoked or unreadable
    G-->>H: deny
  else live
    H->>K: what would it do?
    K-->>H: one or more actions
    H->>G: judge each action
    G-->>H: strictest verdict wins
  end
  H->>L: append the record
  H-->>A: nothing (allow), ask, or deny with a reason
```

An action on the guard's own state is denied first of all (`guard_is_protected`). For any other, the first match decides:

| Order | Rule | Reason |
|---|---|---|
| 1 | Time is up | `task_authority_expired` |
| 2 | Listed as denied | `capability_explicitly_denied` |
| 3 | On no list | `capability_not_delegated` |
| 4 | Resource outside the scope of this capability | `resource_not_in_scope` |
| 5 | Listed as needing confirmation | `capability_requires_confirmation` |
| 6 | Listed as allowed | `capability_delegated` |

Where nobody can be asked, rule 5 becomes a denial: `confirmation_unavailable`. `unknown_verdict` would mean a defect in the grant code, and denies.

The run itself can fail first: `run_not_found`, `run_grant_revoked`, `grant_unreadable`. A crash is `guard_error`; a record that cannot be written is `audit_unavailable`. A call refused because the grant cannot be found or read is not in the log, because there is no run to write it to.

## A grant

```mermaid
stateDiagram-v2
  [*] --> active: morpheus run or issue
  active --> expired: ttl passes
  active --> revoked: the agent ends, or morpheus revoke
  expired --> [*]
  revoked --> [*]
```

A grant cannot be widened or renewed. A run that needs more gets a new one. The agent cannot do it: a command seen to touch the guard's own state is `morpheus.control`, which no profile can grant. A script or inline program that opens the file is not seen. That stops a mistaken agent, not a hostile one ([trust boundaries](trust-boundaries.md)).

## A person's approval

```mermaid
sequenceDiagram
  participant A as Agent
  participant H as Morpheus hook
  participant P as Prompt, or an approval tool
  A->>H: git push origin feat-x
  alt Claude Code, attended, supervised profile
    H-->>A: ask, with the reason
    A->>P: permission request
    P-->>A: yes or no
  else Unattended, or Codex, or OpenCode
    H-->>A: deny. Go on, and report what was left undone
  end
```

Codex runs a call whose hook answers `ask`, and OpenCode's hook has no such answer, so there it becomes a denial. A person approves by starting a run with the wider grant: `--allow git.push=origin/feat-x`.

# What already exists

Read on 2026-12-24 in primary sources. **No product here was installed or run by us**, so "covers" means its source or documents say so. "None found" is not proof of absence. Stars and versions come from the GitHub API on that date.

## Native features of the agents

| | Claude Code 2.1.358 | Codex 0.180.0 | OpenCode 2.6.6 |
|---|---|---|---|
| Rules | allow, ask, deny [V] | Prefix rules, strictest wins [V] | allow, deny, ask; last match wins [V] |
| Model that approves | Auto mode [V] | Auto-review [V] | None found |
| OS sandbox | bubblewrap or Seatbelt, **off** by default [V] | On by default [V] | **None** [V] |
| Hook before a tool call | Yes. Fails **open** unless `onFailure: block` [V] | Same. `ask` is not supported and lets the call run [V] | In-process plugin; a throw blocks [V] |
| Authority for one run, with expiry | None found | None found | None found |
| Test a policy on past sessions | None found | One command at a time [V] | None found |

Sources: [Claude permissions](https://code.claude.com/docs/en/permissions), [hooks](https://code.claude.com/docs/en/hooks), [sandboxing](https://code.claude.com/docs/en/sandboxing), [permission modes](https://code.claude.com/docs/en/permission-modes); Codex [hooks](https://learn.chatgpt.com/docs/hooks), [rules](https://learn.chatgpt.com/docs/agent-configuration/rules), [approvals](https://learn.chatgpt.com/docs/agent-approvals-security); OpenCode [permissions](https://opencode.ai/docs/permissions), [plugins](https://opencode.ai/docs/plugins).

## Projects that guard coding agents

| Project | Licence, stars | Agents | Grant per run with expiry | Replay on real sessions | Verdict |
|---|---|---|---|---|---|
| [provio](https://github.com/writ-agent/provio) | Apache-2.0, 4 | Claude, Codex, others; no OpenCode | None found; one policy file per launch | **Yes** | Closest overall. **Use it instead** if you do not need expiry, revocation or OpenCode |
| [agentjail](https://github.com/LuD1161/agentjail) | Apache-2.0, 107 | Claude, Codex, Cursor | For MCP and connectors only | Viewer only | Strongest enforcement read. Reuse its ideas |
| [Tenuo for Claude Code](https://github.com/tenuo-ai/tenuo-claude-code) | Apache-2.0, 1 | Claude | **Yes**, signed, narrowing. Local mode renews by default | None found | Reference for grants passed between machines |
| [scoped-agent](https://github.com/llmer/scoped-agent) | MIT, 0 | Claude | **Yes** | None found | The same idea in little code. Seven commits, one day |
| [ScopeGate](https://github.com/NexgenSystemsMX/scopegate) | Apache-2.0, 1 | Any, through its MCP gateway | **Yes** | None found | Complement: it holds credentials, but does not see the shell |
| [Sondera hooks](https://github.com/sondera-ai/sondera-coding-agent-hooks) | MIT, 235 | Ten, all three included | None found | None found | Needs a server. Its `ask` appears to let a call run on Codex |
| [Microsoft AGT](https://github.com/microsoft/agent-governance-toolkit) | MIT, 6,855 | All three | Not in the agent plugins | Hand-made fixtures | Avoid as a base: large, and it says parallel Codex hooks can lose audit entries |
| [agent-permissions](https://github.com/ExaDev/agent-permissions) | Apache-2.0, 4 | All three, by writing their config | None found | **Yes**, Claude | Reuse to convert static rules |
| [agent-fence](https://github.com/Abelo9996/agent-fence) | MIT, 0 | Claude, Codex | None found | **Yes** | Confirms that replay is not unique |
| [nah](https://github.com/manuelschipper/nah), [cc-safety-net](https://github.com/kenryu42/cc-safety-net) | MIT, 494 and 2,283 | All three | No | No | Good floor under any grant |
| [dcg](https://github.com/Dicklesworthstone/destructive_command_guard) | MIT plus a rider, 6,457 | Many | Allow once, 24 h | Simulates logs | Avoid: the rider denies rights to named companies |

## Sandboxes

[nono](https://github.com/nolabs-ai/nono) and [OpenShell](https://github.com/ai-openshell/openshell) (Apache-2.0), and the agents' own. They limit what a process can do, whatever its command line says. They are the boundary; a hook is not. **Use one with Morpheus**, not instead of deciding.

## Gateways, policy engines, frameworks, observability

- **MCP gateways** (agentgateway and others) see MCP only, and coding agents work mostly through the shell and file tools.
- **OPA and Cedar** (Apache-2.0) are sound engines without grants, hooks or shell reading. Our rules are a list of names with scopes, so an engine would add a language and remove nothing. Reconsider if rules ever need conditions.
- **LangGraph, OpenAI Agents SDK, Microsoft Agent Framework, CrewAI, Pydantic AI, Temporal**: their approvals cover tools registered inside them, not an existing coding agent. AutoGen is archived. HumanLayer no longer offers its approvals API. Avoid as a base.
- **OpenTelemetry**: no merged convention for an authorization decision; [PR 844](https://github.com/open-telemetry/semantic-conventions-genai/pull/844) proposes one. Our record can be mapped to it when it is merged. Claude Code's own `tool_decision` event does not name the rule that refused a call [V].
- **Phoenix** (Elastic License 2.0) runs as one process and is the lightest viewer if one is wanted. **Langfuse** needs five services. Neither is needed to read one JSON Lines file.

## Evidence on the problem itself

- People approve 93 to 97 % of permission prompts [V, vendor and paper figures]. A prompt is a weak control, and nobody answers one at night.
- One stress test of a model-based approver reports 81 % of forbidden actions let through ([arXiv 2604.04978](https://arxiv.org/abs/2604.04978)); the vendor reports 17 % on 52 cases [C].
- Writing down the authorised scope cut missed violations from 67–92 % to 8–26 % in one study ([arXiv 2611.39420](https://arxiv.org/abs/2611.39420)) [V as reported].

## What is left

No project found covers all of: one grant for one run, expiring and revocable; on shell, files and MCP; the same under Claude Code, Codex and OpenCode; and testable on past sessions. That is a narrow gap, not a moat. Any of the projects above could close it in weeks [O].

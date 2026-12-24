# Troubleshooting

Start with `morpheus report`. It shows the last run, and each refused call with its reason.

| You see | Cause | Do |
|---|---|---|
| `capability_not_delegated` | The run was not given this | If it should have it: start again with `--allow CAPABILITY=RESOURCE` |
| `resource_not_in_scope` | Allowed, but not there | `--folder DIR` for files, `--allow git.push=origin/BRANCH` for a push |
| A refused command that looks harmless | The guard misread it, or could not read it | `morpheus check '…'` shows the actions it saw. Report it with the command |
| `shell.opaque` | It cannot tell what would run | Have the agent write the command out, without `eval` or a computed name |
| `confirmation_unavailable` | The profile says ask, and nobody can be asked: Codex, OpenCode, or an unattended run | Give the permission with `--allow` when you start |
| `guard_is_protected` | The call touches Morpheus's own files or command | Do it yourself, outside the run |
| `task_authority_expired` | `--ttl` is over | Start a new run. A grant is not renewed |
| `run_not_found` | The hook looks in another state folder | Use the same `MORPHEUS_HOME` for `issue` and for the agent |
| `guard_error` | The hook failed. The call was blocked | Read the text after it. Most often Python is older than 3.10: set `MORPHEUS_PYTHON` |
| Exit 3, "hook never reported in" | The agent did not run the hook | Update the agent, or see the versions in [providers.md](../integrations/providers.md) |
| `conflicting_option` | An option that switches the guard off or replaces it | Leave it out. Settings can go in a file the agent already reads; for a folder use `morpheus run --cwd` |
| `other_codex_hooks` | Codex can trust all hooks or none on its command line, and the project or your settings hold others | Run Codex where no other hook is configured |
| The agent tries the same refused thing again | It was told not to; models still do | Harmless: each try is refused. Consider `--deny` with a clearer prompt |

To stop a run now: `morpheus revoke RUN`, or `morpheus revoke --all`. The next tool call is denied. A command that is already running goes on.

# Capabilities: what the guard calls an action

The guard turns every tool call into one or more *actions*. An action is a capability name and, where it makes sense, a resource. The run's grant is then asked about each action, and the strictest answer wins. This page is the specification; `morpheus/guard/actions.py` implements it.

| Capability | Meaning | Resource |
|---|---|---|
| `fs.read` | Read or search files with a file tool | absolute path |
| `fs.write` | Create or change a file: file tools, redirections, `tee`, `cp`, `mv` (source and destination), `sed -i`, `touch`, `mkdir`, `ln`, `chmod`, `chown`, `truncate`, `tar -x`, `unzip`, `rsync`, `curl -o`, `git clone X dir`, and any changing git command run in another folder with `-C` | absolute path |
| `fs.delete` | `rm`, `rmdir`, `unlink`, `shred`, `find … -delete` | absolute path |
| `secrets.read` | Any use of a credential file: private SSH keys, `.env` (not `.env.example`, `.sample`, `.template`, `.dist`, `.defaults`, `.test` or `.ci`), cloud, npm, GitHub, Claude and Codex credential files, `.netrc`, `*.pem`; an `rg --glob` that selects one, not one that leaves it out (`!…`); also commands that print a login token | absolute path, if any |
| `git.commit` | Adds history: `commit`, `merge`, `rebase`, `cherry-pick`, `revert`, `am`, `tag <name>`, `pull` | none |
| `git.push` | Sends to a remote. Not with `--dry-run` | `remote/branch` when both are written out |
| `git.push.force` | Push that can overwrite or delete remote history: `--force`, `-f`, `--force-with-lease`, `+ref`, `--mirror`, `--delete`, `:ref` | same |
| `git.discard` | Throws away local work: `reset --hard`, `clean -f`, `checkout -- path`, `checkout .`, `checkout` of anything that looks like a file, `checkout -B`, `branch -f`, `restore` (unless only `--staged`), `branch -D`, `stash drop`, `stash clear`, `worktree remove --force`, `reflog expire` | none |
| `github.write` | A `gh` or `glab` command that changes something, a writing `gh api` call, a GraphQL mutation. An unknown `gh` verb counts as a write | none |
| `package.publish` | Publishes or changes a published package or image | none |
| `package.install` | Installs, adds or removes dependencies or tools | none |
| `deploy.run` | Changes a hosted environment: Vercel, Netlify, Fly, Wrangler, Supabase, Firebase, Heroku, Railway, Pulumi, CDK, SST, Helm, Terraform, Prisma (against a real database), `gsutil` and `kubectl`: any verb not listed as reading. Also changing calls of `aws`, `gcloud`, `az` | none |
| `auth.login` | Signs in or out of a service, or stores a credential | none |
| `net.fetch` | `curl` or `wget` that only downloads; `git clone` and `git fetch` are ordinary commands | URL host |
| `net.send` | `curl` or `wget` with a body, an upload, or a method other than GET and HEAD, to a host that is not this machine | URL host |
| `net.remote` | `ssh`, `scp`, `sftp`, `rsync` to another host | host |
| `system.admin` | `sudo`, `doas`, `su`, system package managers, services, mounts, shutdown, `crontab` changes | none |
| `process.kill` | `kill`, `pkill`, `killall` | none |
| `agent.launch` | Starts another coding agent from the shell, outside this run's guard | program |
| `agent.spawn` | The harness's own subagent tool; its calls stay under the same guard | none |
| `web.fetch`, `web.search` | The harness's web tools | URL host |
| `mcp.<server>.<tool>` | An MCP tool call | none |
| `code.inline` | Program text handed to an interpreter: `python -c`, a heredoc into `node`, … | program |
| `shell.run` | Any other program whose name is known | program |
| `shell.opaque` | The guard cannot tell what would run: the program name comes from a variable, `eval` of a computed string, text it cannot parse, a script downloaded or decoded and piped to a shell, a git alias or unknown git subcommand, PowerShell or `cmd.exe` | none |
| `morpheus.control` | Touches the guard's own state or command. Never grantable | none |
| `tool.<Name>` | Any other tool of the harness. Profiles name the harmless ones, so a tool that appears in a later version is denied until someone adds it | none |

Rules that hold everywhere:

- A command line is judged by every command in it: across `;`, `&&`, `||`, pipes, newlines, subshells, loops, conditions, functions, command and process substitution, and heredocs fed to a shell.
- Wrappers are looked through: `env`, `command`, `exec`, `nohup`, `nice`, `time`, `timeout`, `setsid`, `stdbuf`, `xargs`, `watch`, `sudo` (which is also `system.admin`), `npx` and similar, `uv run`, `poetry run`, `bundle exec`, `docker exec`, `tmux new-session`, `script -c`, `trap`, `find -exec`, `bash -c`, `eval`, leading assignments, a path in front of a program name, and git's global options.
- Text is not a command: quoted strings given to `echo` or `grep`, commit messages, comments and heredocs written to a file do not count as the commands they mention.
- Help, version and dry-run forms of a changing command are `shell.run`.
- Reading forms are `shell.run`: `git status`, `git stash list`, `gh pr view`, `kubectl get`, `npm view`.
- A relative path is resolved against the call's working directory, and a `cd` with a literal path earlier in the line moves it. A variable is followed when it was given a literal value earlier in the same line. Outside quotes its value is split into words, as the shell does. `$(pwd)`, `$(git rev-parse --show-toplevel)` and `$(mktemp)` are followed too. After `cd a || cd b`, or an assignment that may not have run, the place is unknown. An unknown resource is inside no scope.
- One command can be several actions: `echo x > out.txt` is `shell.run` and `fs.write`.

What it cannot see: what a program does once it runs. `make release`, `./deploy.sh` and `npm run ship` are `shell.run`. Only a sandbox or a missing credential stops those.

What it does not try to judge: SQL given to a database client, containers and volumes on this machine (`docker compose down -v`), and the environment variables the agent already holds (`printenv`). `bench/review-cases.json` lists the known wrong verdicts in both directions.

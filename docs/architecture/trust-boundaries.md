# Trust boundaries

**Protects against:** an agent that is over-eager, confused, or misled by text it read, and does something its owner did not delegate.

**Does not protect against:** a program that wants to get round it. The agent runs as the same user as the guard, and could change the guard's files. Use a sandbox, and give the run no credential it does not need.

| Who | Trusted to | Not trusted to |
|---|---|---|
| The person or script that runs `morpheus run` | Decide what is delegated | |
| The agent and its model | Nothing | Choose, widen or renew a grant |
| Text the agent reads | Nothing | |
| A project's own files | Nothing | Set the profile: none is read from the project folder on its own |
| The hook process | Judge the call it is shown | See what a started program does |

## What gets past it

| Gap | Example | What closes it |
|---|---|---|
| A program's own actions | `make release`, `bash scripts/release.sh` | Sandbox without network, or no credential |
| Inline code that writes elsewhere | `python3 -c "open('../x','w')"` | Sandbox |
| Secrets found by searching | `grep -rn API_KEY .`, `printenv` | Keep them out of the run's environment and folder |
| Commands it misreads | Seven are listed as known in `bench/review-cases.json` | Same. Expect more |
| The first seconds of a run whose agent ignores the hook | An untrusted Codex hook | The launcher stops it within 45 s |

**The reader of shell commands is frozen.** Three hostile reviews each found new misread commands, and automated reviews after them found more than a dozen more, all built on purpose. The next would too. It changes for a mistake seen in real use, or where refusing an odd form takes a line, and not to chase completeness. The last two reports, which split an operator over two lines or build `[[` with braces, are recorded as known misses, not fixed.

## Security review

Reviewed with local, synthetic fixtures only. Each finding is fixed with a test, or listed above.

| Area | Result |
|---|---|
| Wildcard from a wrong type in a grant | Found and fixed |
| Hook crash, timeout, bad JSON, missing file | Denied. Tested with the hook as a real process |
| Grant tampering by command | `morpheus.control`: denied for file tools and commands such as `rm`, `sed -i`, `dd`. **Not** seen through `python3 -c` or `perl -pi` |
| Path tricks: `..`, links, `cd`, variables | Resolved before judging; unknown is outside every scope |
| Secrets in the log | Known token shapes, `KEY=value`, headers and URL passwords are masked. A secret with no recognisable shape can still be written |
| Slow input | A 40 KB word once took 43 s to redact. Bounded, with a test |
| Files on disk | Folder 0700; grant and log 0600 |

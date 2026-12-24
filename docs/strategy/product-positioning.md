# Positioning

> **Morpheus gives one unattended coding-agent run a written, expiring permission, and enforces it in the agent's own hook, the same way under Claude Code, Codex and OpenCode.**

**For:** one developer, or a small team, who lets coding agents work alone for hours and has turned the prompts off to do it.

**The problem:** without prompts an agent holds everything its user holds. Native rules are written per tool vendor, live until someone edits them, and match text. The strict rule set in our benchmark stopped the forbidden steps, and also 18 of 58 permitted ones.

**What it is not:** a sandbox, a gateway, a policy language, an approval app, a cost tracker or an agent framework. Not a defence against code that wants to get past it.

**When not to use it**

- You sit with the agent and answer its prompts.
- The agent runs in a container without credentials or network. That is stronger.
- You only want to stop the worst commands. Take [nah](https://github.com/manuelschipper/nah) or [cc-safety-net](https://github.com/kenryu42/cc-safety-net).
- You need organisation-wide policy. Use the agents' managed settings.

## Commercial potential

Low. Our honest reading:

- **Demand:** no evidence of users: 0 stars, 0 issues. Not tested by asking anyone [U].
- **Competition:** at least a dozen open-source guards, one from Microsoft. Agent vendors add such features themselves, and could add an expiring grant in one release.
- **Defence:** little. The hard part, reading shell commands, is work anyone can repeat, and three reviews showed it is never finished.
- **What could have value:** the labelled command corpus and the benchmark that runs real agents against scripted steps. We found nothing comparable that is open [U]. They would be useful to people who build guards.

Recommendation: keep it as a personal tool and public reference. Spend nothing on commercialisation. Look again only if people outside ask for it.

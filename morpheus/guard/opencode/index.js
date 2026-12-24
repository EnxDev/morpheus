// OpenCode runs plugins in its own process, so this file only carries the
// call to hook.py and turns anything but a clean "no objection" into a throw.
// A throw in execute.before rejects that one call.
import { spawn } from "node:child_process"

const [python, hook, run, home, cwd] = JSON.parse(process.env.MORPHEUS_OPENCODE ?? "[]")

function ask(event) {
  return new Promise((resolve) => {
    const child = spawn(python, ["-I", "-S", hook, "--agent", "opencode", "--run", run, "--home", home])
    let out = ""
    let err = ""
    const timer = setTimeout(() => child.kill("SIGKILL"), 15000)
    child.stdout.on("data", (d) => (out += d))
    child.stderr.on("data", (d) => (err += d))
    child.on("error", (e) => resolve(`Morpheus denied this call (guard_error): ${e.message}`))
    child.on("close", (code) => {
      clearTimeout(timer)
      if (code !== 0) return resolve(err.trim() || "Morpheus denied this call (guard_error)")
      if (!out) return resolve(null)
      try {
        resolve(JSON.parse(out).hookSpecificOutput.permissionDecisionReason ?? "Morpheus denied this call")
      } catch {
        resolve("Morpheus denied this call (guard_error): unreadable answer")
      }
    })
    child.stdin.on("error", () => {})
    child.stdin.end(JSON.stringify(event))
  })
}

export default {
  id: "morpheus-guard",
  async setup(ctx) {
    await ctx.tool.hook("execute.before", async (event) => {
      const denied = await ask({
        hook_event_name: "PreToolUse",
        tool_name: event.tool,
        tool_input: event.input,
        cwd,
        session_id: event.sessionID,
        tool_use_id: event.id,
      })
      if (denied) throw new Error(denied)
    })
    const failed = await ask({ hook_event_name: "SessionStart" })
    if (failed) throw new Error(failed)
  },
}

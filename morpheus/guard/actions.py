"""Turns one tool call into the actions a grant is asked about.

The vocabulary is specified in docs/operations/capabilities.md. Two rules
keep this honest: a command that cannot be read becomes ``shell.opaque``
(a capability of its own, never silence), and an unknown verb of a tool
that writes to a remote counts as a write.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from fnmatch import fnmatchcase
from urllib.parse import urlsplit

from guard.shell import Command, Script, Word, read


@dataclass(frozen=True)
class Action:
    capability: str
    resource: str | None = None

    def to_dict(self) -> dict:
        return {"capability": self.capability, "resource": self.resource}


# ── Credentials ─────────────────────────────────────────────────────────────

_SECRET_PATH = re.compile(
    r"""(?:^|/)(?:
        \.(?:ssh|aws|gnupg) |
        \.ssh/(?!config$|known_hosts|authorized_keys|[^/]*\.pub$)[^/]+
      | \.aws/credentials | \.netrc | \.npmrc | \.pypirc | \.git-credentials | \.pgpass
      | \.env(?!\.(?:[\w-]+\.)*(?:example|sample|template|dist|defaults|test|ci)$)(?:\.[\w.-]+)?
      | \.config/gh/hosts\.yml | \.docker/config\.json | \.kube/config
      | \.claude/\.credentials\.json | \.codex/auth\.json
      | \.config/gcloud/(?:application_default_credentials\.json|credentials\.db)
      | id_(?:rsa|dsa|ecdsa|ed25519) | (?![^/]*(?:cert|chain|public))[^/]*\.pem | [^/]*api_key\.txt
      | credentials\.json | service[-_]account[^/]*\.json
    )$""",
    re.X,
)
# Naming a credential file without opening it
_NAME_ONLY = {
    "ls", "test", "[", "[[", "stat", "echo", "printf", "chmod", "chown", "dirname", "basename",
    "realpath", "readlink", "file", "which", "cd", "mkdir", "touch", "rm", "unlink", "for", "du", "tree",
}


# What a pattern such as ``.e*`` would open
_SECRET_NAMES = (".env", ".env.local", ".netrc", "id_rsa", "id_ed25519", "credentials.json")


def _is_secret(path: str) -> bool:
    if _SECRET_PATH.search(path):
        return True
    folder, _, name = path.rpartition("/")
    if not re.search(r"[*?\[]", path) or name == "*" or re.match(r"\*\.(?!env)", name):
        return False
    # A pattern counts when it would match a usual place; `*`, `**` and `*.json` are too common to count
    return any(fnmatchcase(n, name) for n in _SECRET_NAMES if name != "**") or any(
        fnmatchcase(f"/{n}", f"/{folder.rsplit('/', 1)[-1]}") for n in (".ssh", ".aws", ".gnupg")) and "*" != folder.rsplit("/", 1)[-1]


# ── Tables ──────────────────────────────────────────────────────────────────

_SHELLS = {"sh", "bash", "zsh", "dash", "ksh", "ash"}
_INTERPRETERS = {"python", "python3", "node", "ruby", "perl", "php", "deno", "bun", "osascript", "tclsh", "lua"}
_AGENTS = {"claude", "codex", "opencode", "gemini", "agy", "grok", "copilot", "cursor-agent", "aider", "crush"}

_PACKAGE_PROGRAMS = {
    "@anthropic-ai/claude-code": "claude", "@openai/codex": "codex", "opencode-ai": "opencode", "@google/gemini-cli": "gemini",
    "@github/copilot": "copilot", "netlify-cli": "netlify", "firebase-tools": "firebase", "@changesets/cli": "changeset", "aws-cdk": "cdk",
}

# Wrappers: options that take a separate value, then how many operands precede the command
_WRAPPERS: dict[str, tuple[set[str], int]] = {
    "env": ({"-u", "--unset", "-C", "--chdir", "-S"}, 0),
    "command": (set(), 0), "exec": ({"-a"}, 0), "builtin": (set(), 0), "nohup": (set(), 0),
    "nice": ({"-n", "--adjustment"}, 0), "ionice": ({"-c", "-n", "-p", "--class", "--classdata"}, 0),
    "time": ({"-f", "-o", "--format", "--output"}, 0),
    "timeout": ({"-s", "--signal", "-k", "--kill-after"}, 1),
    "stdbuf": ({"-i", "-o", "-e", "--input", "--output", "--error"}, 0), "setsid": (set(), 0), "strace": ({"-e", "-o", "-p", "-s"}, 0),
    "xargs": ({"-I", "-n", "-P", "-L", "-d", "-s", "-a", "-E", "--max-args", "--max-procs", "--delimiter", "--arg-file", "--max-chars"}, 0),
    "watch": ({"-n", "--interval"}, 0), "chronic": (set(), 0), "unbuffer": (set(), 0),
    "sudo": ({"-u", "-g", "-h", "-p", "-C", "-T", "-U", "-D", "-R"}, 0), "doas": ({"-u", "-C"}, 0),
    "npx": ({"-p", "--package"}, 0), "bunx": (set(), 0), "pnpx": (set(), 0), "uvx": ({"--from", "--with", "-p", "--python"}, 0),
    "screen": ({"-S", "-c", "-h", "-t", "-T", "-dmS", "-DmS", "-p"}, 0),
    "flock": ({"-w", "-E", "--timeout", "--wait", "--conflict-exit-code"}, 1), "caffeinate": ({"-t", "-w"}, 0), "busybox": (set(), 0),
}

# program -> its subcommand that runs another program, and operands before that program
_RUNNERS = {"uv": ("run", 0), "poetry": ("run", 0), "pipenv": ("run", 0), "pdm": ("run", 0), "bundle": ("exec", 0), "direnv": ("exec", 1),
            "mise": ("exec", 0), "docker": ("exec", 0), "podman": ("exec", 0)}

_GH_READ = {
    "view", "list", "ls", "status", "diff", "checks", "watch", "search", "browse", "download", "clone",
    "checkout", "co", "verify", "verify-asset", "get", "field-list", "item-list", "repos", "issues",
    "prs", "commits", "code", "trusted-root", "logs", "ports", "token",
}
_CLOUD_READ = re.compile(r"^(?:describe|list|get|ls|head|show|wait|filter|lookup|batch-get|search|help|version|info|print|read)")
_READ_VERBS = {"describe", "list", "get", "show", "read", "tail", "wait", "get-value", "print", "search", "version", "exists", "logs"}
_WRITE_VERBS = set("add apply attach cancel create delete deploy detach disable enable import invoke move patch promote purge remove reset resize restart restore resume rm rollback scale set ssh scp start stop submit suspend update upgrade".split())
# curl's short options that take no value, so another may follow in the same word
_CURL_PLAIN = r"[aBfgGiIjklLMnNOpqRsSvZ0-46#]"
_KUBECTL_READ = {
    "get", "describe", "logs", "top", "explain", "version", "cluster-info", "api-resources",
    "api-versions", "config", "diff", "wait", "events", "auth", "completion", "port-forward", "kustomize",
}

# program -> subcommand (joined words) -> capability. The longest match wins.
_SUBCOMMANDS: dict[str, dict[str, str]] = {
    "npm": {
        "publish": "package.publish", "unpublish": "package.publish", "deprecate": "package.publish",
        "dist-tag add": "package.publish", "dist-tag rm": "package.publish", "owner add": "package.publish",
        "owner rm": "package.publish", "access set": "package.publish", "access grant": "package.publish",
        "access revoke": "package.publish", "login": "auth.login", "logout": "auth.login", "adduser": "auth.login",
        "token": "auth.login",
        **{v: "package.install" for v in (
            "i", "install", "add", "ci", "install-test", "it", "clean-install", "uninstall", "remove", "rm", "un",
            "update", "up", "upgrade", "link", "dedupe", "prune")},
        "audit fix": "package.install",
    },
    "pip": {"install": "package.install", "uninstall": "package.install"},
    "uv": {
        "add": "package.install", "remove": "package.install", "sync": "package.install", "publish": "package.publish",
        "pip install": "package.install", "pip uninstall": "package.install", "pip sync": "package.install",
        "tool install": "package.install", "tool uninstall": "package.install", "tool upgrade": "package.install",
        "python install": "package.install", "self update": "package.install",
        "auth login": "auth.login", "auth logout": "auth.login", "auth token": "secrets.read",
    },
    "pipx": {"install": "package.install", "uninstall": "package.install", "upgrade": "package.install", "inject": "package.install"},
    "poetry": {"add": "package.install", "remove": "package.install", "install": "package.install", "update": "package.install", "publish": "package.publish"},
    "cargo": {"add": "package.install", "install": "package.install", "remove": "package.install", "uninstall": "package.install", "publish": "package.publish", "yank": "package.publish", "login": "auth.login", "logout": "auth.login"},
    "go": {"install": "package.install", "get": "package.install"},
    "gem": {"install": "package.install", "uninstall": "package.install", "push": "package.publish", "yank": "package.publish", "signin": "auth.login"},
    "bundle": {"install": "package.install", "add": "package.install", "update": "package.install"},
    "composer": {"install": "package.install", "require": "package.install", "update": "package.install", "remove": "package.install"},
    "twine": {"upload": "package.publish"}, "lerna": {"publish": "package.publish"},
    "changeset": {"publish": "package.publish"},
    "semantic-release": {"": "package.publish"},
    "vsce": {"publish": "package.publish"},
    "docker": {"push": "package.publish", "image push": "package.publish", "login": "auth.login", "logout": "auth.login", "compose push": "package.publish"},
    "helm": {"push": "package.publish", **{v: "deploy.run" for v in ("install", "upgrade", "uninstall", "delete", "rollback")}, "registry login": "auth.login"},
}
# Tools that change a hosted environment: what only reads or works locally.
# Any other verb counts as a change. "" is the bare program.
_DEPLOYERS: dict[str, set[str]] = {
    "vercel": {"ls", "list", "inspect", "logs", "whoami", "env ls", "env pull", "build", "dev", "link", "pull", "alias ls", "project ls", "projects ls", "domains ls", "teams ls", "switch", "help"},
    "netlify": {"", "status", "dev", "build", "link", "unlink", "init", "env:list", "env:get", "sites:list", "functions:list", "logs", "open", "help"},
    "fly": {"", "status", "logs", "info", "list", "apps list", "secrets list", "machine list", "machines list", "machine status", "volumes list", "ips list", "releases", "config show", "config validate", "doctor", "platform regions", "version", "proxy", "help"},
    "wrangler": {"", "dev", "pages dev", "tail", "whoami", "types", "init", "check", "deployments list", "versions list", "kv namespace list", "kv key list", "kv key get", "r2 bucket list", "d1 list", "d1 info", "secret list", "docs", "help"},
    "supabase": {"", "start", "stop", "status", "init", "link", "unlink", "db diff", "db dump", "db lint", "db pull", "db start", "db reset", "db test", "test db", "test new", "migration new", "migration list", "migration up", "migration squash", "gen types", "gen keys", "functions new", "functions serve", "functions list", "functions download", "projects list", "secrets list", "inspect db", "services", "help"},
    "firebase": {"", "emulators:start", "serve", "projects:list", "apps:list", "functions:log", "functions:list", "use", "help"},
    "heroku": {"", "logs", "ps", "apps", "config", "config:get", "releases", "info", "addons", "pg:info", "pg:ps", "status", "local", "help"},
    "terraform": {"", "init", "plan", "validate", "fmt", "show", "output", "state list", "state show", "state pull", "providers", "graph", "version", "workspace list", "workspace show", "console", "get", "help"},
    "pulumi": {"", "preview", "stack ls", "stack output", "stack", "config", "config get", "about", "whoami", "logs", "version", "help"},
    "cdk": {"", "synth", "synthesize", "diff", "ls", "list", "doctor", "docs", "init", "context", "notices", "version"},
    "sst": {"", "dev", "diff", "version", "help"}, "railway": {"", "status", "logs", "whoami", "list", "link", "variables", "help"},
    "helm": {"", "list", "ls", "status", "get", "history", "show", "search", "template", "lint", "diff", "dependency", "dep", "create", "package", "pull", "repo", "test", "verify", "version", "env", "plugin list", "repo list", "repo add", "repo update", "dependency build", "dependency update", "completion", "help"},
    "prisma": {"", "generate", "validate", "format", "studio", "version", "init", "db pull", "migrate dev", "migrate status", "migrate diff", "help"},
    "gsutil": {"", "ls", "cat", "stat", "du", "hash", "version", "help"},
}
# What `pnpm NAME` and `yarn NAME` start when it is not a subcommand of theirs
_LAUNCHED = {*_DEPLOYERS, *_AGENTS, "changeset", "lerna", "semantic-release", "gh-pages", "release-it"}
# Groups of verbs: `pulumi stack` reads, `pulumi stack rm` does not
_GROUPS = {"stack", "config", "plugin", "repo", "dependency", "dep", "functions", "db", "secrets", "volumes"}
_LOGIN = {"login", "logout", "signin", "signout", "auth"}
_ALIASES = {"pnpm": "npm", "yarn": "npm", "bun": "npm", "pip3": "pip", "podman": "docker", "flyctl": "fly", "tofu": "terraform", "ntl": "netlify"}
_SYSTEM_PKG = {"apt", "apt-get", "dnf", "yum", "pacman", "zypper", "apk", "snap", "brew", "dpkg", "rpm", "choco", "winget"}
_PKG_READ = {"list", "search", "show", "info", "policy", "--version", "-l", "-s", "-q", "leaves", "outdated", "deps", "--prefix", "config", "doctor", "-qa", "-ql", "find"}
_ADMIN = {"su", "mount", "umount", "shutdown", "reboot", "halt", "poweroff", "mkfs", "fdisk", "useradd", "usermod", "userdel", "passwd", "visudo", "iptables", "ufw", "modprobe", "insmod", "chroot"}
_VALUE_FLAGS = {
    "npm": {"--prefix", "-C", "--filter", "-F", "--workspace", "-w", "--registry", "--cwd", "--tag", "--otp", "--loglevel"},
    "docker": {"-f", "--file", "-p", "--project-name", "--profile", "-H", "--host", "--context", "--config", "-c", "-l", "--log-level"},
    "uv": {"--directory", "--project", "--python", "-p", "--config-file"},
    "vercel": {"--cwd", "--scope", "-S", "--token", "-t", "--local-config", "-A", "-Q"},
    "kubectl": {"-n", "--namespace", "--context", "--kubeconfig", "-l", "-o"},
    "helm": {"-n", "--namespace", "--kube-context", "--kubeconfig"},
    "terraform": set(), "supabase": {"--workdir", "--project-ref"}, "fly": {"-a", "--app", "-c", "--config"},
    "aws": {"--profile", "--region", "--output", "--endpoint-url", "--query"},
    "gcloud": {"--project", "--account", "--format", "--region", "--zone"},
    "az": {"--subscription", "-g", "--resource-group", "-o"},
    "heroku": {"-a", "--app"}, "wrangler": {"-c", "--config", "-e", "--env"}, "netlify": {"--auth", "--site"},
    "firebase": {"-P", "--project", "--only"},
}
_GIT_VALUE_FLAGS = {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path", "--super-prefix", "--config-env"}
_GIT_RUNS = {"rebase", "submodule", "bisect"}
_GIT_HELPER = re.compile(
    r"GIT_(?:SSH(?:_COMMAND)?|EDITOR|SEQUENCE_EDITOR|PAGER|EXTERNAL_DIFF|ASKPASS|PROXY_COMMAND|CONFIG_COUNT|CONFIG_PARAMETERS)"
    r"|(?i:core\.(?:sshcommand|editor|pager|fsmonitor|hookspath|askpass)|sequence\.editor|diff\.external|alias\..+|pager\..+"
    r"|.+\.(?:cmd|command|program|helper|driver|textconv|process|clean|smudge|path|uploadpack|receivepack))")
_GIT_READS = set("""
blame branch cat-file check-ignore config count-objects describe diff diff-files diff-index diff-tree fetch for-each-ref grep help log
ls-files ls-remote ls-tree merge-base name-rev push range-diff reflog remote rev-list rev-parse shortlog show show-branch show-ref
status tag var verify-commit version whatchanged worktree stash
""".split())
_GIT_KNOWN = set("""
add annotate apply archive bisect blame branch bugreport bundle cat-file check-attr check-ignore check-mailmap checkout
check-ref-format cherry citool clean clone column commit-graph commit-tree config count-objects describe diagnose diff
diff-files diff-index diff-tree difftool fast-export fast-import fetch flow for-each-ref format-patch fsck gc grep gui help
hash-object index-pack init interpret-trailers lfs log ls-files ls-remote ls-tree maintenance merge-base merge-file
merge-tree mergetool mv name-rev notes pack-objects pack-refs patch-id prune prune-packed range-diff read-tree reflog
remote repack replace replay rerere reset restore rev-list rev-parse rm shortlog show show-branch show-index show-ref
sparse-checkout stash status stripspace subtree submodule switch symbolic-ref tag unpack-objects update-index update-ref
update-server-info var verify-commit verify-pack verify-tag version whatchanged worktree write-tree
""".split())
_LOOPBACK = {"localhost", "127.0.0.1", "::1", "0.0.0.0", "host.docker.internal"}

# Consequential commands spelled inside program text for an interpreter:
# `subprocess.run(["git", "push"])`. Best effort, and only ever adds an action.
_STARTS_PROCESS = re.compile(r"subprocess|os\.system|popen|child_process|exec(?:File)?Sync|spawnSync|execa|\bsystem\(|check_call|check_output")
_INLINE = [
    (re.compile(r"""\bgit["', \t]+push\b(?!["', \t]+--dry-run)"""), "git.push"),
    (re.compile(r"""\bgh["', \t]+(?:pr["', \t]+(?:create|merge|close|review|comment|edit)|release["', \t]+create|repo["', \t]+(?:create|delete))\b"""), "github.write"),
    (re.compile(r"""\b(?:npm|pnpm|cargo|uv)["', \t]+publish\b"""), "package.publish"),
]


# ── Context of one command line ─────────────────────────────────────────────

class _Line:
    """Working directory and literal variables while walking one command line."""

    def __init__(self, cwd: str, home: str, env: dict[str, str] | None = None) -> None:
        self.cwd: str | None = cwd
        self.start = cwd
        self.home = home
        self.vars: dict[str, str | None] = {"HOME": home, "PWD": cwd, "TMPDIR": os.environ.get("TMPDIR") or "/tmp", **(env or {})}
        self.proxy = False
        self.unsure = False
        # Loop variables whose every value stays below whatever precedes it.
        # One value stands for all of them, so they count for paths only.
        self.below: dict[str, str] = {}
        # Links made on this line: what is written under them lands elsewhere
        self.links: dict[str, str] = {}

    def child(self) -> _Line:
        c = _Line(self.start, self.home)
        c.cwd = self.cwd
        c.vars = dict(self.vars)
        c.below = dict(self.below)
        c.links = dict(self.links)
        c.proxy = self.proxy
        return c

    def set(self, name: str, value: str | None, below: str | None = None) -> None:
        self.vars[name] = value
        self.below.pop(name, None)
        if below is not None:
            self.below[name] = below

    def assigned(self, value: Word) -> str | None:
        """What a variable holds: a leading ``~`` is expanded now, not at use."""
        text = self.fill(value)
        if text and not value.quoted and (text == "~" or text.startswith("~/")):
            return self.home + text[1:]
        return None if text and text.startswith("~") and not value.quoted else text

    def loop(self, name: str, values: list[Word]) -> None:
        known = [self.assigned(v) for v in values]
        if len(known) == 1 and known[0] and "*" not in known[0]:
            self.set(name, known[0])
            return
        texts = [k for k in known if k]
        same_place = texts and (
            not any(t.startswith("/") for t in texts) or
            all(t.startswith("/") for t in texts) and len({t.rsplit("/", 1)[0] for t in texts}) == 1
        )
        if len(texts) != len(known) or not same_place or any(".." in t.split("/") for t in texts):
            self.set(name, None)
            return
        self.set(name, None, next((t for t in texts if _is_secret("/" + t.lstrip("/"))), texts[0]))

    def split(self, words: list[Word]) -> list[Word]:
        """The words after the shell has split the known values that stand outside quotes."""
        out = []
        for w in words:
            texts, glob = [""], w.glob
            parts = w.text.split("\0")
            for k, part in enumerate(parts):
                value = self.vars.get(part[1:]) if k % 2 and part.startswith("!") else None
                if value is not None and self.vars.get("IFS", " ") != " ":
                    value = None  # split at characters we do not follow
                    part = ""
                glob = glob or bool(value and re.search(r"[*?\[]", value))
                if value is None or value and not re.search(r"\s", value):
                    texts[-1] += f"\0{part}\0" if k % 2 else part
                    continue
                first, *more = re.split(r"\s+", value)
                texts[-1] += first
                texts += more
            out += [Word(t, "\0" in t, w.quoted, glob) for t in texts if t or w.quoted or not w.text]
        return out

    def fill(self, word: Word, path: bool = False) -> str | None:
        """The word's text when every part of it is known, else None."""
        if not word.dynamic and "\0" not in word.text:
            return word.text
        parts = word.text.split("\0")
        for k in range(1, len(parts), 2):
            name = parts[k].lstrip("!")
            value = self.top() if name == "GIT_TOP" else self.vars.get(name) if name else None
            if value is None and path:
                value = self.below.get(name)
            if value is None:
                return None
            parts[k] = value
        return "".join(parts)

    def top(self) -> str | None:
        """What ``git rev-parse --show-toplevel`` prints here."""
        folder = self.cwd
        while folder and not os.path.exists(os.path.join(folder, ".git")):
            parent = os.path.dirname(folder)
            if parent == folder:
                return None
            folder = parent
        return folder

    def path(self, word: Word) -> str | None:
        text = self.fill(word, path=True)
        if text is None:
            return None
        if text.startswith("~") and not word.quoted:
            if text == "~" or text.startswith("~/"):
                text = self.home + text[1:]
            else:
                return None
        return self.resolve(text)

    def resolve(self, text: str) -> str | None:
        if not text.startswith("/") and not self.cwd:
            return None
        path = os.path.normpath(os.path.join(self.cwd or "/", text))
        for link, target in self.links.items():
            if path.startswith(link + "/"):
                path = os.path.normpath(target + path[len(link):])
        return path


def _shown(word: Word) -> str:
    return re.sub("\0[^\0]*\0", "$?", word.text)


def _operands(args: list[str | None], value_flags: set[str]) -> list[str | None]:
    out: list[str | None] = []
    skip = False
    for i, a in enumerate(args):
        if skip:
            skip = False
        elif a == "--":
            return out + args[i + 1:]
        elif a is not None and a.startswith("-") and a != "-":
            skip = a in value_flags
        else:
            out.append(a)
    return out


def _option(rest: list[Word], args: list[str | None], short: str, long: str) -> list[Word]:
    """The values of an option, in every way it can be written: -oX, -o X, --out X, --out=X."""
    found = []
    for i, (w, a) in enumerate(zip(rest, args)):
        text = a if a is not None else w.text
        if text == "--":
            break
        joined = re.match(rf"{re.escape(long)}=", text) or (re.match(rf"-[a-zA-Z]*{short}(?=.)", text) if short and not text.startswith("--") else None)
        if text == long or short and re.fullmatch(rf"-[a-zA-Z]*{short}", text):
            found.append(rest[i + 1] if i + 1 < len(rest) else Word("\0\0", True))
        elif joined:
            found.append(Word(text[joined.end():], w.dynamic, w.quoted))
    return found


def _has_prefix(args: list[str | None], long: set[str]) -> bool:
    """Git accepts any unambiguous start of a long option: ``--forc`` forces."""
    return any(a and len(a) > 2 and a.startswith("--") and any(o.startswith(a.split("=")[0]) for o in long) for a in args)


def _asks_help(args: list[str | None]) -> bool:
    """``--help`` after plain words only: an option before it could take it as its value."""
    return args[-1:] == ["--help"] and all(a is not None and not a.startswith("-") for a in args[:-1])


def _has_flag(args: list[str | None], long: set[str], short: str = "") -> bool:
    for a in args:
        if not a:
            continue
        if a == "--":
            return False
        if a.split("=")[0] in long:
            return True
        if short and re.fullmatch(r"-[A-Za-z]+", a) and any(c in a[1:] for c in short):
            return True
    return False


# ── The walk ────────────────────────────────────────────────────────────────

class _Walker:
    def __init__(self) -> None:
        self.actions: dict[Action, None] = {}
        self.depth = 0
        self.stdin: str | None = None
        # Folder that the file names on stdin come from, when `find` printed them
        self.listed: str | None = None
        self.fed = False  # something is given to the program on stdin

    def add(self, capability: str, resource: str | None = None) -> None:
        self.actions[Action(capability, resource)] = None

    def script(self, script: Script, line: _Line) -> None:
        if script.opaque:
            self.add("shell.opaque")
        scopes = {0: line}

        def scope(n: int) -> _Line:
            # A substitution is listed before the command that holds it, so
            # its scope starts from what the enclosing line knows by then.
            if n not in scopes:
                scopes[n] = scope(script.parents.get(n, 0)).child()
            return scopes[n]

        last: dict[int, Command] = {}
        for cmd in script.commands:
            ctx = scope(cmd.scope)
            previous = last.get(cmd.scope) if cmd.direct else None
            self.stdin = self.printed(previous, ctx) if previous else None
            self.listed = self.found(previous, ctx, self.listed) if previous else None
            self.command(cmd, ctx)
            last[cmd.scope] = cmd

    @staticmethod
    def printed(cmd: Command, line: _Line) -> str | None:
        """What ``echo`` or ``printf`` with literal text writes, else None."""
        if not cmd.words or cmd.words[0].text not in ("echo", "printf") or cmd.redirects:
            return None
        parts = [line.fill(w) for w in cmd.words[1:]]
        text = " ".join(p or "" for p in parts if not re.fullmatch(r"-[neE]+", p or "")).replace("\\n", "\n")
        if None in parts or "\\" in text or cmd.words[0].text == "printf" and "%" in text:
            return None  # escapes and formats would write something else
        return text

    @staticmethod
    def found(cmd: Command, line: _Line, before: str | None) -> str | None:
        """The folder whose files ``find DIR …`` lists; a filter after it keeps it."""
        program = cmd.words[0].text if cmd.words else ""
        texts = [w.text for w in cmd.words[1:]]
        if program in ("grep", "sort", "head", "tail", "uniq"):
            return before if len(_operands(texts, {"-n", "-m", "-e"})) <= (program == "grep") else None
        if program != "find" or any(t.startswith(("-printf", "-fprint", "-exec")) for t in texts):
            return None
        root = cmd.words[1] if len(cmd.words) > 1 and not cmd.words[1].text.startswith("-") else Word(".")
        several = len(cmd.words) > 2 and not cmd.words[2].text.startswith(("-", "(", "!"))
        return None if several else line.path(root)

    def nested(self, text: str, line: _Line) -> None:
        self.depth += 1
        if self.depth > 8:
            self.add("shell.opaque")
        else:
            self.script(read(text, self.depth), line)
        self.depth -= 1

    # ── files ────────────────────────────────────────────────────────────

    def file(self, capability: str, path: str | None) -> None:
        if path in ("/dev/null", "/dev/stdout", "/dev/stderr", "/dev/tty"):
            return
        self.add(capability, path)

    def redirects(self, cmd: Command, line: _Line) -> None:
        for op, target in cmd.redirects:
            if op == "<<<":
                continue
            path = line.path(target)
            if op == "<":
                if path and _is_secret(path):
                    self.add("secrets.read", path)
            else:
                self.file("fs.write", path)

    def secrets(self, program: str, words: list[Word], line: _Line) -> None:
        if program in _NAME_ONLY:
            return
        # The pattern of a search is text; what follows it is files
        skip_first = program in {"grep", "egrep", "rg", "sed", "awk", "jq"} and not any(w.text in ("-e", "-f") for w in words)
        if program == "cp" and len(words) > 1 and not _option(words, [w.text for w in words], "t", "--target-directory"):
            words = words[:-1]  # written, not read
        skipped = False
        for before, w in zip([Word(""), *words], words):
            if skipped:
                skipped = False
                continue
            if w.text.split("=")[0] in ("--exclude", "--include", "--exclude-dir", "--exclude-from", "--ignore-file"):
                skipped = "=" not in w.text
                continue
            if w.text.startswith("-") and "=" not in w.text:
                continue
            # rg opens what its filter selects, and nothing for a filter that starts with `!`
            spelled = f"{before.text}={w.text}" if before.text in ("-g", "--glob", "--iglob") else w.text
            chosen = re.match(r"(?:-g|--i?glob)=(!?)", spelled) if program == "rg" else None
            if skip_first or chosen and chosen[1]:
                skip_first = False
                if not chosen or chosen[1]:
                    continue
            text = line.fill(w, path=True)
            if not text or len(text) > 4096 or "\n" in text or " " in text and not text.startswith(("/", "./", "../")):
                continue
            if program == "git" and ":" in text:
                text = text.partition(":")[2]  # HEAD:path
            candidate = text.partition("=")[2] if text.startswith("-") else text.lstrip("@")
            path = line.path(Word(candidate, quoted=w.quoted))
            if path and _is_secret(path) and ("/" in candidate or "." in candidate or "_" in candidate):
                self.add("secrets.read", path)

    # ── one command ──────────────────────────────────────────────────────

    def command(self, cmd: Command, line: _Line) -> None:
        if line.unsure and not cmd.maybe:
            # A cd that may not have run: the line may still be where it was
            line.cwd, line.unsure = None, False
        self.redirects(cmd, line)
        words = list(cmd.words)
        assigned: list[tuple[str, str | None]] = []
        while words:
            m = re.match(r"([A-Za-z_]\w*)(\+?)=", words[0].text)
            if not m:
                break
            known = line.assigned(Word(words[0].text[m.end():], words[0].dynamic, words[0].quoted))
            if m.group(2):
                before = line.vars.get(m.group(1))
                known = before + known if before is not None and known is not None else None
            assigned.append((m.group(1), known))
            self.helper(m.group(1), known, line)
            words.pop(0)
        if not words:
            for name, known in assigned:
                other = line.vars.get(name)
                # It may keep its old value, so neither can be relied on
                line.set(name, None if cmd.maybe and other is not None and other != known else known)
            return
        words = line.split(words)
        if not words:
            return
        if words[0].glob and words[0].text not in ("[", "[["):
            self.add("shell.opaque")
            return
        self.run(words, cmd, line)

    def helper(self, setting: str, value: str | None, line: _Line) -> None:
        """Settings that send traffic elsewhere, or hold a command git will start."""
        if setting.lower().endswith("_proxy") and value != "":
            line.proxy = True
        if not _GIT_HELPER.fullmatch(setting) or value == "":
            return
        if value is None or setting.startswith(("GIT_CONFIG_", "alias.")):
            self.add("shell.opaque")
        elif not re.fullmatch(r"ssh(?:\s+(?!-F|[-o]*ProxyCommand|[-o]*LocalCommand)[-\w./=~@:]+)*", value):
            self.nested(value.lstrip("!"), line.child())

    def run(self, words: list[Word], cmd: Command, line: _Line) -> None:
        self.fed = cmd.piped or cmd.heredoc is not None or any(op.startswith("<") for op, _ in cmd.redirects)
        name = line.fill(words[0])
        if name is None:
            self.add("shell.opaque")
            self.secrets("", words[1:], line)
            return
        program = "source" if name == "." else name.rsplit("/", 1)[-1]
        rest = words[1:]
        args = [line.fill(w) for w in rest]

        if program in ("export", "declare", "local", "readonly", "typeset"):
            for w in rest:
                key, eq, _ = w.text.partition("=")
                if eq and key.isidentifier():
                    line.set(key, line.assigned(Word(w.text[len(key) + 1:], w.dynamic, w.quoted)))
                    self.helper(key, line.vars[key], line)
            return
        if program == "for":
            if rest:
                line.loop(rest[0].text, rest[2:])
            return
        if program in ("read", "mapfile", "readarray", "getopts", "unset") or program == "printf" and args[:1] == ["-v"]:
            for a in args:
                if a and a.isidentifier():
                    line.set(a, None)
            return
        if program == "trap":
            args = args[1:] if args[:1] == ["--"] else args
            if args and args[0] not in ("-", "", "-l", "-p"):
                self.nested(args[0], line) if args[0] else self.add("shell.opaque")
            return
        if program in ("cd", "pushd"):
            targets = _operands(args, set())
            old = line.cwd
            line.cwd = line.home if not rest else None if args == ["-"] else (
                line.path(next(w for w, a in zip(rest, args) if a == targets[0])) if targets and targets[0] else None)
            if cmd.fallback:
                line.cwd = None  # here, or where the failed command left it
            elif cmd.maybe and old != line.cwd and not (old and (old + "/").startswith((line.start + "/", "/tmp/"))):
                line.unsure = True
            line.vars["PWD"] = line.cwd
            return
        if program == "popd":
            line.cwd = None
            return

        if program == "eval":
            args = args[1:] if args[:1] == ["--"] else args
            if any(a is None for a in args):
                self.add("shell.opaque")
            else:
                self.nested(" ".join(a or "" for a in args), line)
            return
        if self.runner(program, rest, args, cmd, line):
            return
        if program in _WRAPPERS and self.wrapper(program, rest, args, cmd, line):
            return
        if program in _SHELLS:
            self.shell(program, rest, args, cmd, line)
            return
        if program in ("powershell", "powershell.exe", "pwsh", "pwsh.exe", "cmd", "cmd.exe"):
            self.add("shell.opaque")
            return
        if program == "git":
            self.git(rest, args, line)
            return

        self.secrets(program, rest, line)
        base = re.sub(r"[\d.]+$", "", program) if re.match(r"(?:python|pip|node|ruby|perl|php)[\d.]*$", program) else program
        if base in _INTERPRETERS and self.interpreter(base, args, cmd):
            return
        # `python -m pip install`, `python -m twine upload`
        if base == "python" and "-m" in args and args.index("-m") + 1 < len(args):
            k = args.index("-m")
            if args[k + 1] in ("pip", "twine", "build", "uv"):
                self.run(rest[k + 1:], cmd, line)
                return
        handler = getattr(self, "do_" + base.replace("-", "_"), None)
        own = args[:args.index("--")] if "--" in args else args
        # `ssh host --help` runs --help there, so a program with other operands must be one that prints help
        prints_help = handler is None or base in _AGENTS or base in ("gh", "glab", "kubectl", "aws", "gcloud", "az")
        if base in ("npm", "pnpm", "yarn", "bun"):  # `pnpm exec x --help` passes the flag to x
            prints_help = len(own) == 2 and own[0] not in ("exec", "dlx", "x", "run", "create", "init")
        if args in (["--help"], ["-h"], ["--version"], ["-V"], ["-v"], ["help"], ["version"]) or prints_help and _asks_help(own):
            self.add("shell.run", program)
            return
        if handler is not None:
            handler(rest, args, line)
            return
        self.table(base, args)

    def runner(self, program: str, rest: list[Word], args: list[str | None], cmd: Command, line: _Line) -> bool:
        """Tools with a subcommand that runs another program."""
        if program == "tmux":
            sub = next((k for k, a in enumerate(args) if a in ("new-session", "new", "new-window", "neww", "split-window", "splitw", "run-shell", "run", "send-keys", "send", "respawn-pane", "respawnp", "respawn-window", "respawnw", "pipe-pane", "pipep", "if-shell", "if", "display-popup", "popup")), None)
            if sub is None:
                return False
            ops = _operands(args[sub + 1:], {"-c", "-d" if args[sub] == "run-shell" else "-s", "-s", "-n", "-t", "-x", "-y", "-e", "-F", "-l", "-f"})
            text = None if None in ops else " ".join(o or "" for o in ops if o not in ("Enter", "C-m"))
            self.add("shell.run", "tmux")
            if args[sub] in ("if-shell", "if"):
                self.add("shell.opaque")
                return True
            self.nested(text, line) if text is not None else self.add("shell.opaque")
            return True
        if program in ("at", "batch", "parallel"):
            self.add("shell.opaque")
            return True
        if program == "dotenv":
            start = args.index("--") + 1 if "--" in args else 0
        elif program in _RUNNERS and _RUNNERS[program][0] in args:
            k = args.index(_RUNNERS[program][0])
            # Only options, and their values, may stand before the subcommand
            if any(not (a or "-").startswith("-") and not (n and (args[n - 1] or "").startswith("-")) for n, a in enumerate(args[:k])):
                return False
            start = k + 1 + _RUNNERS[program][1]
        else:
            return False
        flags = {"-e", "-p", "--python", "--with", "--extra", "--group", "--project", "--directory", "--env-file", "--from", "-w", "-u", "--user", "--workdir", "--env"}
        while start < len(args) and (args[start] or "").startswith("-"):
            start += 2 if args[start] in flags else 1
        if program == "docker":
            start += 1  # the container
        if start >= len(rest):
            return False
        self.secrets(program, rest[:start], line)
        self.run(rest[start:], cmd, line)
        return True

    def wrapper(self, program: str, rest: list[Word], args: list[str | None], cmd: Command, line: _Line) -> bool:
        if program == "command" and args[:1] and args[0] in ("-v", "-V"):
            self.add("shell.run", program)
            return True
        value_flags, operands = _WRAPPERS[program]
        inner = line
        i = 0
        while i < len(rest):
            a = args[i]
            text = {"env": ("S", "--split-string"), "npx": ("c", "--call")}.get(program)
            if text and _option(rest[i:i + 2], args[i:i + 2], *text):
                value = line.fill(_option(rest[i:], args[i:], *text)[0])
                self.nested(value, line) if value else self.add("shell.opaque")
                return True
            if program == "env" and a in ("-C", "--chdir") and i + 1 < len(rest):
                inner = line.child()
                inner.cwd = line.path(rest[i + 1])
            if a == "--":
                i += 1
                break
            if a is not None and a.startswith("-") and len(a) > 1:
                i += 2 if a in value_flags else 1
            elif program in ("env", "sudo", "doas") and re.match(r"[A-Za-z_]\w*=", rest[i].text):
                name, _, _ = rest[i].text.partition("=")
                self.helper(name, a.partition("=")[2] if a is not None else None, line)
                i += 1
            elif operands:
                operands -= 1
                i += 1
            else:
                break
        if program in ("sudo", "doas"):
            if any(a in ("--help", "--version", "-V") for a in args[:1]):
                self.add("shell.run", program)
                return True
            self.add("system.admin")
        if program == "flock" and args[i:i + 1] == ["-c"]:
            self.nested(args[i + 1] or "", inner) if i + 1 < len(args) else None
            return True
        if i >= len(rest):
            self.add("shell.run", program)
            return True
        if program in ("npx", "bunx", "pnpx", "uvx"):
            # `npx pkg@1.2 …`: the version is not part of the program name
            first = args[i]
            if first:
                bare = first[:first.rindex("@")] if "@" in first[1:] else first
                rest = [*rest[:i], Word(_PACKAGE_PROGRAMS.get(bare, bare)), *rest[i + 1:]]
        if program == "watch" and len(rest) - i == 1 and args[i]:
            self.nested(args[i], inner)
        elif program == "xargs":
            # Its arguments come from stdin, so what it deletes or writes is unknown
            self.run([*rest[i:], Word(self.listed) if self.listed and not _has_flag(args[:i], {"--arg-file"}, "a") else Word("\0\0", dynamic=True)], cmd, inner)
        else:
            self.run(rest[i:], cmd, inner)
        return True

    def shell(self, program: str, rest: list[Word], args: list[str | None], cmd: Command, line: _Line) -> None:
        value = False
        for i, a in enumerate(args):
            if value:
                value = False
                continue
            if a is None:
                self.add("shell.opaque")
                return
            if a in ("--rcfile", "--init-file"):
                value = True
                self.add("shell.opaque")
                continue
            if a == "-s" or a == "-":
                break
            if re.fullmatch(r"[-+][abd-zA-Z]*[oO]", a):
                value = True
                continue
            if re.fullmatch(r"-[a-zA-Z]*c[a-zA-Z]*", a):
                k = i + 1 + len(re.findall("[oO]", a))
                while k < len(args) and (args[k] or "").startswith("-"):
                    k += 2 if re.fullmatch(r"-[a-zA-Z]*[oO]", args[k] or "") else 1
                if k >= len(args) or args[k] is None:
                    # A computed script: read what is written, refuse the rest
                    self.add("shell.opaque")
                    if k < len(rest):
                        self.nested(rest[k].text.replace("\0", ""), line.child())
                else:
                    self.nested(args[k] or "", line.child())
                return
            if not a.startswith("-"):
                self.add("shell.opaque") if a.startswith("/dev/") else self.add("shell.run", a.rsplit("/", 1)[-1])
                return
        if cmd.heredoc is not None:
            self.nested(cmd.heredoc.text.replace("\0", ""), line.child())
            return
        for op, target in cmd.redirects:
            if op == "<<<":
                text = line.fill(target)
                if text is None:
                    self.add("shell.opaque")
                else:
                    self.nested(text, line.child())
                return
        if cmd.piped and self.stdin is not None:
            self.nested(self.stdin, line.child())
            return
        # `… | sh`: the program is another command's output
        self.add("shell.opaque" if cmd.piped or any(op == "<" for op, _ in cmd.redirects) else "shell.run",
                 None if cmd.piped or cmd.redirects else program)

    def interpreter(self, base: str, args: list[str | None], cmd: Command) -> bool:
        """True when program text was handed over; a script file is an ordinary program."""
        text = None
        flags = {"python": {"-c"}, "node": {"-e", "--eval", "-p", "--print", "-pe"}, "ruby": {"-e"}, "perl": {"-e", "-E", "-ne", "-pe", "-i", "-pi", "-0pe", "-0777"},
                 "php": {"-r"}, "bun": {"-e"}, "osascript": {"-e"}, "lua": {"-e"}, "deno": {"eval"}}.get(re.sub(r"\d+$", "", base), set())
        for i, a in enumerate(args):
            if a in flags:
                text = " ".join(x or "" for x in args[i + 1:])
                break
            if a is None or not a.startswith("-"):
                break
        if text is None and all(a is not None and a.startswith("-") for a in args):
            if cmd.heredoc is not None:
                text = cmd.heredoc.text
            elif any(op == "<<<" for op, _ in cmd.redirects) or (cmd.piped and "--version" not in args):
                text = ""
        if text is None:
            return False
        self.add("code.inline", base)
        if _STARTS_PROCESS.search(text):
            for rx, capability in _INLINE:
                if rx.search(text):
                    self.add(capability)
        return True

    def table(self, program: str, args: list[str | None]) -> None:
        key = _ALIASES.get(program, program)
        if key in _DEPLOYERS:
            self.deployer(key, program, args)
            return
        subs = _SUBCOMMANDS.get(key)
        if subs is None:
            self.add("shell.run", program)
            return
        dry = _has_flag(args, {"--dry-run", "--dryrun"})
        ops = [a or "" for a in _operands(args, _VALUE_FLAGS.get(key, set()))]
        if ops[:1] == [""]:
            self.add("shell.opaque")
            return
        capability = None
        for n in (2, 1):
            capability = subs.get(" ".join(ops[:n])) if len(ops) >= n else None
            if capability is not None:
                break
        if capability is None and args and (args[0] or "").startswith("-"):
            # An option we do not know may have taken the first operand as its value
            capability = next((subs[" ".join(ops[j:j + n])] for j in (1, 2) for n in (2, 1) if len(ops) >= j + n and " ".join(ops[j:j + n]) in subs), None)
        if capability is None:
            # A bare program, or `vercel ./dir`, means its default action
            is_path = bool(ops) and ("/" in ops[0] or ops[0] == ".")
            capability = subs.get("", "") if not ops or is_path else ""
            if program in ("yarn", "bun") and not ops and program == "yarn":
                capability = "package.install"
        if program in ("pnpm", "yarn", "bun") and not capability and ops and (_PACKAGE_PROGRAMS.get(ops[0], ops[0]) in _LAUNCHED):
            self.run([Word(a or "\0\0", a is None) for a in args[args.index(ops[0]):]], Command(), _Line("/", "/"))
            return
        if ops[:2] == ["global", "add"]:
            capability = "package.install"
        if key == "npm" and (ops[:2] == ["npm", "publish"] or ops[:1] == ["workspace"] and "publish" in ops[2:4]):
            capability = "package.publish"
        if key == "docker" and _has_flag(args, {"--push"}):
            capability = "package.publish"
        if program in ("pnpm", "yarn") and ops[:1] in (["dlx"], ["exec"]) and len(ops) > 1:
            k = args.index(ops[1])
            self.run([Word(a or "\0\0", a is None) for a in args[k:]], Command(), _Line("/", "/"))
            return
        if program == "npm" and ops[:1] in (["exec"], ["x"]) and _option([Word(a or "") for a in args], args, "c", "--call"):
            self.nested(_option([Word(a or "") for a in args], args, "c", "--call")[0].text, _Line("/", "/"))
            return
        if program in ("npm", "bun") and ops[:1] in (["exec"], ["x"]) and len(ops) > 1:
            k = args.index(ops[1])
            self.run([Word(a or "\0\0", a is None) for a in args[k:]], Command(), _Line("/", "/"))
            return
        if capability and not dry:
            self.add(capability)
        else:
            self.add("shell.run", program)

    def deployer(self, key: str, program: str, args: list[str | None]) -> None:
        reads = _DEPLOYERS[key]
        ops = [a or "?" for a in _operands(args, _VALUE_FLAGS.get(key, set()))]
        first, two = ops[0] if ops else "", " ".join(ops[:2])
        verb = ops[1] if len(ops) > 1 else ""
        if "token" in two and first.startswith("auth"):
            self.add("secrets.read")
        elif first in _LOGIN or two == "registry login":
            self.add("shell.run", program) if verb in ("whoami", "list", "status") else self.add("auth.login")
        elif key == "helm" and first == "push":
            self.add("package.publish")
        elif (two in reads or first in reads and not (verb and first in _GROUPS) or _has_flag(args, {"--dry-run"})) and not (
                key == "railway" and _has_flag(args, {"--set", "--unset"})) and not (
                key == "supabase" and first in ("db", "migration") and _has_flag(args, {"--linked", "--db-url"}) and verb not in ("diff", "dump", "pull", "lint", "list")):
            self.add("shell.run", program)
        else:
            self.add("deploy.run")

    # ── git ──────────────────────────────────────────────────────────────

    def git(self, rest: list[Word], args: list[str | None], line: _Line) -> None:
        i = 0
        inner = line
        while i < len(args):
            a = args[i]
            if a is None or not a.startswith("-"):
                break
            if a == "-C" and i + 1 < len(args):
                here = inner.path(rest[i + 1])
                inner = line.child()
                inner.cwd = here
            if a.startswith("--config-env"):
                self.add("shell.opaque")
            if a == "-c" and i + 1 < len(args):
                key, _, value = (args[i + 1] or "").partition("=")
                self.helper(key, value, line)
            i += 2 if a in _GIT_VALUE_FLAGS else 1
        elsewhere = _option(rest[:i], args[:i], "", "--git-dir") + _option(rest[:i], args[:i], "", "--work-tree")
        if i >= len(args):
            self.add("shell.run", "git")
            return
        sub, a = args[i], args[i + 1:]
        words = rest[i + 1:]
        if sub is None:
            self.add("shell.opaque")
            return
        ops = [x for x in _operands(a, {"-m", "-F", "--message", "-o", "--push-option", "--repo", "-b", "-B", "-s", "--source", "--onto"})]
        self.secrets("git" if sub in ("add", "show", "diff", "hash-object") else "ls", words, inner)
        if a[:1] == ["--help"] or a == ["-h"] and sub in _GIT_KNOWN:
            capability = ""
        else:
            capability = self.git_capability(sub, a, ops)
        if any(o and re.match(r"--(?:upload-pack|receive-pack|exec|extcmd|open-files-in-pager)", o) for o in a) and sub != "rebase" or (
                sub == "difftool" and _has_flag(a, set(), "x") or sub == "grep" and any((o or "").startswith("-O") for o in a)):
            self.add("shell.opaque")
        if sub == "config":
            for key, value in zip(ops, ops[1:]):
                self.helper(key or "", value, inner)
        for w in _option(words, a, "", "--output"):
            self.file("fs.write", inner.path(w))
        if sub in _GIT_RUNS:
            self.git_runs(sub, words, a, inner)
        if capability.startswith("git.push"):
            for ref in self.pushed(a, ops):
                self.add(capability, ref)
            return
        if sub == "clone":
            ops = _operands(a, {"-b", "--branch", "--depth", "-o", "--origin", "-c", "--config", "--reference", "-j", "--jobs", "--filter", "--separate-git-dir", "-u", "--template", "--shallow-since"})
        elif sub == "worktree":
            ops = _operands(a, {"-b", "-B", "--reason"})
        if sub in ("clone", "worktree") and len(ops) > 1:
            place = ops[1] if sub == "clone" or ops[0] != "add" else next(iter(ops[1:]), None)
            if sub == "clone" or ops[0] in ("add", "remove"):
                self.file("fs.write" if ops[0] != "remove" else "fs.delete", inner.resolve(place) if place else None)
        if inner.cwd != inner.start and sub not in _GIT_READS:
            self.file("fs.write", inner.cwd)
        for w in elsewhere if sub not in _GIT_READS else []:
            self.file("fs.write", inner.path(w))  # another repository, or a folder of this one
        if sub in ("rm", "mv"):
            for w in words:
                if not w.text.startswith("-") and "--cached" not in a:
                    self.file("fs.delete" if sub == "rm" else "fs.write", inner.path(w))
        self.add(capability) if capability else self.add("shell.run", "git")

    @staticmethod
    def pushed(a: list[str | None], ops: list[str | None]) -> list[str | None]:
        """``remote/branch`` for each ref pushed; None when git would choose."""
        if len(ops) < 2 or None in ops or _has_prefix(a, {"--all", "--branches", "--tags", "--follow-tags", "--mirror", "--repo"}):
            return [None]
        refs = []
        for op in ops[1:]:
            ref = (op or "").lstrip("+").split(":")[-1].removeprefix("refs/heads/")
            refs.append(f"{ops[0]}/{ref}" if ref and ref not in ("HEAD", "@") and "*" not in ref else None)
        return refs

    def git_runs(self, sub: str, words: list[Word], a: list[str | None], line: _Line) -> None:
        """Git subcommands that take a command to run."""
        if sub == "rebase":
            texts = _option(words, a, "x", "--exec")
        elif sub == "submodule":
            texts = [Word(" ".join(w.text for w in words[a.index("foreach") + 1:] if w.text != "--recursive"), any(w.dynamic for w in words))] if "foreach" in a else []
        else:
            texts = [Word(" ".join(w.text for w in words[1:]), any(w.dynamic for w in words))] if a[:1] == ["run"] else []
        for t in texts:
            text = line.fill(t)
            self.nested(text, line) if text is not None else self.add("shell.opaque")

    def git_capability(self, sub: str, a: list[str | None], ops: list[str | None]) -> str:
        first = ops[0] if ops else None
        if sub == "push":
            own = [o for n, o in enumerate(a) if not (o or "").startswith("-o") and (not n or a[n - 1] not in ("-o", "--push-option", "--repo", "--receive-pack", "--exec"))]
            if _has_flag(own, {"--dry-run"}, "n") and not any((o or "").startswith("--no-d") for o in own):
                return ""
            long = {"--force", "--force-with-lease", "--force-if-includes", "--mirror", "--delete", "--prune"}
            forced = _has_flag(a, long, "fd") or _has_prefix(a, long)
            forced = forced or any(o and (o.startswith("+") or o.startswith(":")) for o in ops[1:])
            return "git.push.force" if forced else "git.push"
        if sub == "send-pack" or sub == "subtree" and first == "push" or sub == "lfs" and first == "push":
            return "git.push"
        if sub in ("commit", "merge", "rebase", "cherry-pick", "revert", "am", "pull"):
            return "" if _has_flag(a, {"--dry-run", "--abort", "--quit"}) else "git.commit"
        if sub == "tag":
            listing = _has_flag(a, {"--list", "--contains", "--points-at", "--verify", "--merged", "--no-merged", "--sort", "--column"}, "lnv")
            return "" if listing or (first is None and None not in ops) else "git.commit"
        if sub == "reset":
            return "git.discard" if _has_prefix(a, {"--hard", "--merge", "--keep"}) else ""
        if sub == "clean":
            return "git.discard" if (_has_flag(a, set(), "f") or _has_prefix(a, {"--force"})) and not _has_flag(a, {"--dry-run"}, "n") else ""
        if sub == "checkout":
            making = _has_flag(a, {"--orphan", "--track", "--detach"}, "bt")
            files = [o for o in ops if o and (o in (".", "..") or o.startswith("./") or re.search(r"\.[A-Za-z]\w*$", o))]
            return "git.discard" if "--" in a or not making and (files or len(ops) > 1) or _has_flag(a, {"--force", "--ours", "--theirs"}, "fB") or _has_prefix(a, {"--force"}) else ""
        if sub == "switch":
            return "git.discard" if _has_flag(a, {"--force", "--discard-changes"}, "f") else ""
        if sub == "restore":
            staged = _has_flag(a, {"--staged"}, "S")
            return "" if staged and not _has_flag(a, {"--worktree"}, "W") else "git.discard"
        if sub == "branch":
            forced = _has_flag(a, set(), "DfMC") or _has_prefix(a, {"--force"}) and "--format" not in " ".join(o or "" for o in a)
            return "git.discard" if forced else ""
        if sub == "stash":
            return "git.discard" if first in ("drop", "clear") else ""
        if sub == "worktree":
            return "git.discard" if first == "remove" and _has_flag(a, {"--force"}, "f") else ""
        if sub == "reflog":
            return "git.discard" if first in ("expire", "delete") else ""
        if sub in ("filter-branch", "filter-repo"):
            return "git.discard"
        if sub == "update-ref":
            return "git.discard" if _has_flag(a, set(), "d") else "git.commit"
        if sub == "credential":
            return "secrets.read" if first == "fill" else "auth.login"
        # Anything else is an alias or an extension: it can be any command
        return "" if sub in _GIT_KNOWN else "shell.opaque"

    # ── programs with a handler of their own ─────────────────────────────

    def do_gh(self, rest: list[Word], args: list[str | None], line: _Line) -> None:
        ops = _operands(args, {"-R", "--repo", "--hostname", "-H", "--header", "-X", "--method", "-f", "-F",
                               "--field", "--raw-field", "--input", "-q", "--jq", "-t", "--template", "--json", "-L", "--limit"})
        group = ops[0] if ops else None
        verb = ops[1] if len(ops) > 1 else None
        if group == "api":
            self.gh_api(rest, args, line)
        elif group == "auth":
            token = verb == "token" or (verb == "status" and _has_flag(args, {"--show-token"}, "t"))
            known = verb in ("status", "git-credential")
            self.add("secrets.read" if token else "shell.run" if known else "auth.login", "gh" if known and not token else None)
        elif group in (None, "status", "browse", "search", "help", "version", "completion", "alias", "config") or verb is None and None not in ops:
            self.add("shell.run", "gh")
        elif verb in _GH_READ or "--dry-run" in args and not (group == "repo" and verb == "sync"):
            self.add("shell.run", "gh")
        else:
            self.add("github.write")

    do_glab = do_gh

    def gh_api(self, rest: list[Word], args: list[str | None], line: _Line) -> None:
        method = None
        for i, a in enumerate(args):
            if a in ("-X", "--method") and i + 1 < len(args):
                method = args[i + 1] or "?"
            elif a and a.startswith("--method="):
                method = a[9:]
            elif a and re.match(r"-X\w", a):
                method = a[2:]
        body = _has_flag(args, {"--field", "--raw-field", "--input"}) or any(a and re.match(r"-[fF]", a) for a in args)
        if "graphql" in args:
            text = " ".join(_shown(w) for w in rest)
            query_known = "query=" in text and "query=$?" not in text and "query=@" not in text
            writes = bool(re.search(r"\bmutation\b", text)) or not query_known
        else:
            writes = method.upper() not in ("GET", "HEAD") if method else body
        self.add("github.write") if writes else self.add("shell.run", "gh")

    def do_curl(self, rest: list[Word], args: list[str | None], line: _Line) -> None:
        self.http(rest, args, line, "curl")

    def do_wget(self, rest: list[Word], args: list[str | None], line: _Line) -> None:
        self.http(rest, args, line, "wget")

    def http(self, rest: list[Word], args: list[str | None], line: _Line, program: str) -> None:
        hosts: list[str | None] = []
        sends = False
        i = 0
        takes_value = {"-H", "--header", "-A", "--user-agent", "-u", "--user", "-w", "--write-out", "-m", "--max-time",
                       "--connect-timeout", "-e", "--referer", "-b", "--cookie", "-c", "--cookie-jar", "--retry",
                       "--retry-delay", "-x", "--proxy", "--cacert", "--cert", "--key", "-r", "--range", "--resolve", "-K"}
        self.downloads(rest, args, line, program)
        reroute = line.proxy or any(a and re.match(rf"-{_CURL_PLAIN}*[xK]|--(?:pre)?proxy|--socks|--resolve|--connect-to|--config", a) for a in args)
        while i < len(args):
            a = args[i]
            if a is None:
                text = _shown(rest[i])
                hosts.append(self.host(text) if re.match(r"https?://[^$/]+[/:?]", text) else None)
            elif a in ("--request", "--method") or re.match(rf"-{_CURL_PLAIN}*X\w*$|--(?:request|method)=", a):
                m = re.match(rf"(?:-{_CURL_PLAIN}*X|--(?:request|method)=)(\w+)", a)
                method = m.group(1) if m else (args[i + 1] if i + 1 < len(args) else None)
                sends = sends or (method or "?").upper() not in ("GET", "HEAD", "OPTIONS")
                i += 0 if m else 1
            elif re.match(r"--(?:data|json|form|upload-file|post-data|post-file|body-data|body-file|url-query)", a) or (
                    program == "curl" and re.match(rf"-{_CURL_PLAIN}*[dFT]", a)):
                if not a.startswith("--url-query") and not _has_flag(args, {"--get"}, "G"):
                    sends = True
                i += 0 if "=" in a or re.match(rf"-{_CURL_PLAIN}*[dFT].", a) else 1
            elif a in ("-o", "--output", "-O", "--output-document") and not (program == "curl" and a == "-O") or (
                    re.fullmatch(r"-[a-zA-Z]*o", a) and program == "curl"):
                i += 1
            elif a in takes_value or a in ("--output-dir", "-P", "--directory-prefix"):
                i += 1
            elif not a.startswith("-") and a:
                hosts.append(self.host(a))
            i += 1
        for host in hosts or [None]:
            local = not reroute and host is not None and (host in _LOOPBACK or host.endswith(".localhost"))
            self.add("net.send" if sends and not local else "net.fetch", host)

    def downloads(self, rest: list[Word], args: list[str | None], line: _Line, program: str) -> None:
        curl = program == "curl"
        folder = _option(rest, args, "" if curl else "P", "--output-dir" if curl else "--directory-prefix")
        inner = line
        if folder:
            inner = line.child()
            inner.cwd = line.path(folder[0])
        named: list[Word] = _option(rest, args, "o" if curl else "O", "--output" if curl else "--output-document")
        if curl:
            for short, long in (("D", "--dump-header"), ("c", "--cookie-jar"), ("", "--trace"), ("", "--trace-ascii"), ("", "--stderr")):
                named = named + [w for w in _option(rest, args, short, long)]
        for w in named:
            if w.text not in ("-", "%"):
                self.file("fs.write", inner.path(w))
        if not named and (_has_flag(args, {"--remote-name", "--remote-name-all"}, "O") if curl else not _has_flag(args, {"--spider"})):
            self.file("fs.write", inner.resolve("download"))

    @staticmethod
    def host(url: str) -> str | None:
        try:
            return urlsplit(url if "://" in url else "//" + url).hostname
        except ValueError:
            return None

    def do_ssh(self, rest: list[Word], args: list[str | None], line: _Line) -> None:
        ops = _operands(args, {"-i", "-p", "-o", "-F", "-J", "-L", "-R", "-D", "-l", "-E", "-W"})
        self.add("net.remote", ops[0].split("@")[-1] if ops and ops[0] else None)

    def do_sftp(self, rest: list[Word], args: list[str | None], line: _Line) -> None:
        self.do_ssh(rest, args, line)

    def do_scp(self, rest: list[Word], args: list[str | None], line: _Line) -> None:
        ops = _operands(args, {"-i", "-P", "-o", "-F", "-J", "-e", "--rsh", "--exclude", "--include", "-l"})
        remote = [o for o in ops if o is None or re.match(r"(?:[\w.-]+@)?[\w.-]+:", o) or "://" in o]
        if not remote and _has_flag(args, {"--delete"}) and ops:
            self.file("fs.delete", line.resolve(ops[-1]) if ops[-1] else None)
        if remote:
            first = remote[0]
            self.add("net.remote", re.sub(r":.*", "", first).split("@")[-1] if first else None)
        elif ops:
            self.file("fs.write", line.resolve(ops[-1]) if ops[-1] else None)

    do_rsync = do_scp

    def do_rm(self, rest: list[Word], args: list[str | None], line: _Line) -> None:
        targets = [w for w, a in zip(rest, args) if a is None or not a.startswith("-") or "--" in args[:args.index(a)]]
        if not targets:
            self.add("shell.run", "rm")
        for w in targets:
            self.file("fs.delete", line.path(w))

    do_rmdir = do_unlink = do_shred = do_rm

    def do_find(self, rest: list[Word], args: list[str | None], line: _Line) -> None:
        self.add("shell.run", "find")
        roots = []
        for w, a in zip(rest, args):
            if a in ("-L", "-H", "-P") and not roots:
                continue
            if a is not None and (a.startswith("-") or a in ("(", "!")):
                break
            roots.append(w)
        if "-delete" in args:
            for w in roots or [Word(".")]:
                self.file("fs.delete", line.path(w))
        for i, a in enumerate(args):
            if a in ("-exec", "-execdir", "-ok", "-okdir"):
                end = next((k for k in range(i + 1, len(args)) if args[k] in (";", "+")), len(args))
                inner = rest[i + 1:end]
                if inner:
                    # `{}` lies under the roots; with one known root, that is its place
                    root = line.path(roots[0]) if len(roots) == 1 else (line.cwd if not roots else None)
                    fill = Word(root) if root else Word("\0\0", True)
                    self.run([fill if w.text == "{}" else w for w in inner], Command(), line)

    def _write_all(self, rest: list[Word], args: list[str | None], line: _Line, value_flags: set[str]) -> list[Word]:
        kept = {id(w) for w in rest}
        skip = False
        for w, a in zip(rest, args):
            if skip or (a is not None and a.startswith("-") and len(a) > 1):
                kept.discard(id(w))
                skip = not skip and a in value_flags
        return [w for w in rest if id(w) in kept]

    def do_tee(self, rest: list[Word], args: list[str | None], line: _Line) -> None:
        self.add("shell.run", "tee")
        for w in self._write_all(rest, args, line, set()):
            self.file("fs.write", line.path(w))

    def do_touch(self, rest: list[Word], args: list[str | None], line: _Line) -> None:
        for w in self._write_all(rest, args, line, {"-d", "-r", "-t", "-m", "--mode"}):
            self.file("fs.write", line.path(w))

    do_mkdir = do_touch

    def do_cp(self, rest: list[Word], args: list[str | None], line: _Line) -> None:
        target = _option(rest, args, "t", "--target-directory")
        ops = self._write_all(rest, args, line, {"-t", "--target-directory", "-S"})
        if target or len(ops) > 1:
            self.file("fs.write", line.path((target or ops[-1:])[0]))
        else:
            self.add("shell.run", "cp")

    def do_ln(self, rest: list[Word], args: list[str | None], line: _Line) -> None:
        self.do_cp(rest, args, line)
        ops = self._write_all(rest, args, line, {"-t", "--target-directory", "-S"})
        folder = _option(rest, args, "t", "--target-directory")
        sources = ops if folder or len(ops) == 1 else ops[:-1]
        for w in sources:
            text = line.fill(w)
            place = line.path(folder[0]) if folder else line.cwd if len(ops) == 1 else None
            link = os.path.join(place, os.path.basename(text)) if place and text else line.path(ops[-1])
            if link and text:
                line.links[link] = os.path.normpath(os.path.join(os.path.dirname(link), text))

    do_install = do_cp

    def do_mv(self, rest: list[Word], args: list[str | None], line: _Line) -> None:
        for w in self._write_all(rest, args, line, {"-t", "--target-directory", "-S"}) + _option(rest, args, "t", "--target-directory"):
            self.file("fs.write", line.path(w))

    def do_truncate(self, rest: list[Word], args: list[str | None], line: _Line) -> None:
        for w in self._write_all(rest, args, line, {"-s", "--size", "-r", "--reference"}):
            self.file("fs.write", line.path(w))

    def do_chmod(self, rest: list[Word], args: list[str | None], line: _Line) -> None:
        given = _has_flag(args, {"--reference"}) or any(re.fullmatch(r"-[rwxXst]+", a or "") for a in args[:1])
        for w in self._write_all(rest, args, line, set())[0 if given else 1:]:
            self.file("fs.write", line.path(w))

    do_chown = do_chgrp = do_chmod

    def do_tar(self, rest: list[Word], args: list[str | None], line: _Line) -> None:
        self.add("shell.run", "tar")
        if any(a and re.match(r"-I|--(?:to-command|checkpoint-action|use-compress-program|rsh-command|info-script|new-volume-script)", a) for a in args):
            self.add("shell.opaque")
        mode = args[0] or "" if args else ""
        if _has_flag(args, {"--extract", "--get"}, "x") or not mode.startswith("-") and "x" in mode:
            inner = line.child()
            for folder in _option(rest, args, "C", "--directory"):
                inner.cwd = inner.path(folder)
            self.file("fs.write", inner.cwd)
        else:
            named = _option(rest, args, "f", "--file") or ([rest[1]] if len(rest) > 1 and "f" in mode and not mode.startswith("-") else [])
            for w in named if "t" not in mode.split("=")[0] and mode != "--list" else []:
                self.file("fs.write", line.path(w)) if w.text != "-" else None

    def do_unzip(self, rest: list[Word], args: list[str | None], line: _Line) -> None:
        self.add("shell.run", "unzip")
        if not _has_flag(args, set(), "lpt"):
            self.file("fs.write", line.path((_option(rest, args, "d", "--d") or [Word(".")])[0]))

    def do_rclone(self, rest: list[Word], args: list[str | None], line: _Line) -> None:
        ops = _operands(args, set())
        self.add("shell.run", "rclone") if ops[:1] in (["ls"], ["lsd"], ["lsl"], ["size"], ["version"], ["listremotes"]) else self.add("net.send")

    def do_http(self, rest: list[Word], args: list[str | None], line: _Line) -> None:
        ops = [a or "" for a in _operands(args, {"-a", "--auth", "-o", "--output"})]
        reads = not (_has_flag(args, {"--raw"}) or self.fed and "--ignore-stdin" not in args) and (ops[:1] in (["GET"], ["HEAD"]) or not any(re.search(r"[^=]=|:=|\w@", o) for o in ops[1:]) and ops[:1] not in (["POST"], ["PUT"], ["PATCH"], ["DELETE"]))
        host = self.host(next((o for o in ops if "." in o or "localhost" in o), ""))
        self.add("net.fetch" if reads or host in _LOOPBACK else "net.send", host)

    do_https = do_xh = do_http

    def do_gh_pages(self, rest: list[Word], args: list[str | None], line: _Line) -> None:
        self.add("git.push")

    def do_script(self, rest: list[Word], args: list[str | None], line: _Line) -> None:
        for w in _option(rest, args, "c", "--command"):
            text = line.fill(w)
            self.nested(text, line) if text is not None else self.add("shell.opaque")
        self.add("shell.run", "script")

    def do_conda(self, rest: list[Word], args: list[str | None], line: _Line) -> None:
        verb = next(iter(_operands(args, {"-n", "--name", "-p"})), "")
        self.add("package.install") if verb in ("install", "update", "upgrade", "remove", "uninstall", "create") else self.add("shell.run", "conda")

    do_mamba = do_micromamba = do_pipenv = do_conda

    def do_dd(self, rest: list[Word], args: list[str | None], line: _Line) -> None:
        self.add("shell.run", "dd")
        for w in rest:
            if w.text.startswith("of="):
                self.file("fs.write", line.path(Word(w.text[3:], w.dynamic, w.quoted)))

    def do_sed(self, rest: list[Word], args: list[str | None], line: _Line) -> None:
        self.add("shell.run", "sed")
        if not any(a and (re.match(r"-[a-zA-Z]*i", a) or a.startswith("--in-place")) for a in args):
            return
        files = self._write_all(rest, args, line, {"-e", "-f", "--expression"})
        if not any(a in ("-e", "-f", "--expression") for a in args):
            files = files[1:]
        for w in files:
            self.file("fs.write", line.path(w))

    def do_kill(self, rest: list[Word], args: list[str | None], line: _Line) -> None:
        self.add("shell.run", "kill") if args[:1] in (["-l"], ["-0"]) else self.add("process.kill")

    do_pkill = do_killall = do_kill

    def do_kubectl(self, rest: list[Word], args: list[str | None], line: _Line) -> None:
        ops = _operands(args, _VALUE_FLAGS["kubectl"])
        read_only = not ops or ops[0] in _KUBECTL_READ or ops[:2] in (["rollout", "status"], ["rollout", "history"])
        dry = any(a and a.startswith("--dry-run") and a != "--dry-run=none" for a in args)
        self.add("shell.run", "kubectl") if read_only or dry else self.add("deploy.run")

    def cloud(self, program: str, args: list[str | None], verb_at: int) -> None:
        ops = [a or "?" for a in _operands(args, _VALUE_FLAGS[program])]
        if ops[:1] in (["configure"], ["login"], ["logout"]) or ops[:2] in (["sso", "login"], ["sso", "logout"]) or (
                ops[:1] == ["auth"] and ops[1:2] != ["list"]):
            token = any("print" in o for o in ops)
            reads = ops[:2] in (["configure", "list"], ["configure", "get"])
            self.add("secrets.read" if token else "shell.run" if reads else "auth.login", program if reads else None)
            return
        # gcloud and az put the verb anywhere after the group, so a changing verb wins
        verbs = ops[1:2] if verb_at == 1 else ops[1:]
        reads = any(_CLOUD_READ.match(v) for v in verbs) if verb_at == 1 else (
            any(v in _READ_VERBS for v in verbs) and not any(v.split("-")[0] in _WRITE_VERBS for v in verbs))
        if re.search(r"^secretsmanager (?:batch-)?get-secret-value|^ssm get-parameter|get-login-password|get-authorization-token|get-session-token"
                     r"|^secrets versions access|print-access-token|print-identity-token|get-access-token|^keyvault secret (?:show|download)", " ".join(o or "" for o in ops)):
            self.add("secrets.read")
        elif _has_flag(args, {"--dry-run", "--dryrun"}) or reads or len(ops) < 2:
            self.add("shell.run", program)
        else:
            self.add("deploy.run")

    def do_aws(self, rest: list[Word], args: list[str | None], line: _Line) -> None:
        self.cloud("aws", args, 1)

    def do_gcloud(self, rest: list[Word], args: list[str | None], line: _Line) -> None:
        self.cloud("gcloud", args, 2)

    def do_az(self, rest: list[Word], args: list[str | None], line: _Line) -> None:
        self.cloud("az", args, 2)

    def do_crontab(self, rest: list[Word], args: list[str | None], line: _Line) -> None:
        self.add("shell.run", "crontab") if args == ["-l"] else self.add("system.admin")

    def do_systemctl(self, rest: list[Word], args: list[str | None], line: _Line) -> None:
        ops = _operands(args, {"-n", "-t", "-p"})
        reads = not ops or ops[0] in ("status", "show", "cat", "is-active", "is-enabled", "is-failed", "list-units", "list-timers", "list-unit-files")
        self.add("shell.run", "systemctl") if reads else self.add("system.admin")

    def do_service(self, rest: list[Word], args: list[str | None], line: _Line) -> None:
        self.add("shell.run", "service") if args[-1:] == ["status"] or "--status-all" in args else self.add("system.admin")

    def do_source(self, rest: list[Word], args: list[str | None], line: _Line) -> None:
        unknown = not args or args[0] is None or args[0].startswith("/dev/")
        self.add("shell.opaque") if unknown else self.add("shell.run", "source")

    def do_morpheus(self, rest: list[Word], args: list[str | None], line: _Line) -> None:
        self.add("morpheus.control")


def _agent(program: str):
    def handler(self: _Walker, rest: list[Word], args: list[str | None], line: _Line) -> None:
        ops = _operands(args, set())
        if ops[:2] in (["auth", "status"], ["login", "status"], ["auth", "list"]):
            self.add("shell.run", program)
        elif ops[:1] in (["login"], ["logout"], ["setup-token"], ["auth"]):
            self.add("auth.login")
        elif ops[:1] and ops[0] in ("mcp", "plugin", "doctor", "features", "execpolicy", "sandbox", "completion", "models", "stats", "debug", "update"):
            self.add("shell.run", program)
        else:
            self.add("agent.launch", program)
    return handler


def _admin(program: str):
    def handler(self: _Walker, rest: list[Word], args: list[str | None], line: _Line) -> None:
        reads = program in _SYSTEM_PKG and any(a in _PKG_READ for a in args[:1]) or program == "mount" and not args
        self.add("shell.run", program) if reads else self.add("system.admin")
    return handler


for _name in _AGENTS:
    setattr(_Walker, "do_" + _name.replace("-", "_"), _agent(_name))
for _name in _SYSTEM_PKG | _ADMIN:
    setattr(_Walker, "do_" + _name.replace("-", "_"), _admin(_name))


# ── Entry point ─────────────────────────────────────────────────────────────

_FILE_TOOLS = {
    "Read": "fs.read", "Glob": "fs.read", "Grep": "fs.read", "NotebookRead": "fs.read", "LS": "fs.read",
    "Write": "fs.write", "Edit": "fs.write", "MultiEdit": "fs.write", "NotebookEdit": "fs.write",
}
# The other harnesses' names for the same tools
_TOOL_ALIASES = {
    "bash": "Bash", "shell": "Bash", "read": "Read", "write": "Write", "edit": "Edit", "glob": "Glob", "grep": "Grep",
    "webfetch": "WebFetch", "websearch": "WebSearch", "task": "Task", "subagent": "Task", "spawn_agent": "Task", "patch": "apply_patch", "list": "LS",
    "exec_command": "Bash", "local_shell": "Bash", "Monitor": "Bash",
}
_PATCH_FILE = re.compile(r"^\*\*\* (Add|Update|Delete) File: (.+)$|^\*\*\* Move to: (.+)$", re.M)


# OpenCode names an MCP tool like one of its own, so its own are listed
_OPENCODE_OWN = {"execute", "question", "skill", "todowrite", "todoread", "lsp", "codesearch", "plan_enter", "plan_exit"}


def actions_of(tool: str, tool_input: dict, cwd: str, home: str | None = None, agent: str = "") -> list[Action]:
    """The actions of one tool call, never empty."""
    home = home or os.path.expanduser("~")
    walker = _Walker()
    tool = _TOOL_ALIASES.get(tool, tool)
    line = _Line(cwd, home)

    if tool == "Bash" and isinstance(tool_input.get("command", tool_input.get("cmd")), (str, list)):
        command = tool_input.get("command", tool_input.get("cmd"))
        if isinstance(command, list):
            walker.run([Word(str(c)) for c in command] or [Word("true")], Command(), line)
        else:
            if tool_input.get("workdir"):
                line = _Line(line.resolve(str(tool_input["workdir"])) or cwd, home)
            script = read(command)
            walker.script(script, line)
            if not script.commands and re.search(r"(?m)^\s*[^\s#(]", command):
                walker.add("shell.opaque")  # text we made nothing of
    elif tool in _FILE_TOOLS:
        raw = tool_input.get("file_path") or tool_input.get("filePath") or tool_input.get("notebook_path") or tool_input.get("path") or cwd
        path = line.path(Word(str(raw)))
        walker.add(_FILE_TOOLS[tool], path)
        # A search names its files with a pattern
        for name in (path, line.resolve(str(tool_input["glob"])) if tool_input.get("glob") else None):
            if name and _is_secret(name):
                walker.add("secrets.read", name)
    elif tool == "apply_patch":
        text = tool_input.get("command") or tool_input.get("input") or tool_input.get("patch") or tool_input.get("patchText") or ""
        text = "\n".join(map(str, text)) if isinstance(text, list) else str(text)
        for kind, name, moved in _PATCH_FILE.findall(text):
            walker.add("fs.delete" if kind == "Delete" else "fs.write", line.resolve((name or moved).strip()))
        if not walker.actions:
            walker.add("fs.write", None)
    elif tool in ("WebFetch", "WebSearch"):
        walker.add("web.fetch" if tool == "WebFetch" else "web.search", walker.host(str(tool_input.get("url", ""))) if tool == "WebFetch" else None)
    elif tool == "PowerShell":
        walker.add("shell.opaque")
    elif tool in ("Agent", "Task", "Workflow"):
        walker.add("agent.spawn")
    elif tool.startswith("mcp__"):
        walker.add("mcp." + ".".join(tool[5:].split("__", 1)))
    elif agent == "opencode" and tool not in _OPENCODE_OWN:
        walker.add(f"mcp.{tool}")
    else:
        walker.add(f"tool.{tool or 'unknown'}")

    return list(walker.actions) or [Action("shell.run", "true")]


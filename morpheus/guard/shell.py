"""Reads a bash command line and returns every simple command in it.

This is a reader, not a shell: nothing is expanded or run. Whatever it
cannot follow is reported in ``Script.opaque`` so the caller can refuse
it, never dropped in silence.

Standard library only: a hook starts one process per tool call, so
import time is paid on every call.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

_META = set(" \t\n;&|()<>")
_KEYWORDS = {
    "if", "then", "else", "elif", "fi", "while", "until", "do", "done",
    "!", "time", "{", "}", "coproc",
}
_MAX_DEPTH = 24
_MKTEMP = re.compile(r"mktemp(?: -d)?(?: -t [\w.-]+| /tmp/[\w.-]+)?")
# Substitutions that give one name or number, so they cannot move a path elsewhere
_ONE_NAME = re.compile(r"date(?: -u)?(?: [\"']?\+(?:%[A-Za-z]|[-_: T]|\.(?!\.))*[\"']?)?|seq [\d ]+|whoami|hostname|uuidgen|nproc|git rev-parse --short[\w= -]*")
_FOLDER = {"pwd": "\0PWD\0", "git rev-parse --show-toplevel": "\0GIT_TOP\0"}


@dataclass
class Word:
    """One shell word with quotes removed.

    ``dynamic`` marks a value only the shell can know. ``$NAME`` stays in
    ``text`` as ``\\0NAME\\0`` so a caller that knows the variable can fill
    it in, or ``\\0!NAME\\0`` outside quotes, where the shell splits its value
    into words. Any other expansion is ``\\0\\0``.
    """

    text: str
    dynamic: bool = False
    quoted: bool = False
    # Holds an unquoted ``*``, ``?`` or ``[``
    glob: bool = False


@dataclass
class Command:
    words: list[Word] = field(default_factory=list)
    # (operator, target): "<", ">", ">>", "<<<", … — not fd duplications
    redirects: list[tuple[str, Word]] = field(default_factory=list)
    redirected: bool = False  # also by `2>&1` and heredocs, which add nothing to redirects
    heredoc: Word | None = None
    # True when this command's stdin is the previous command's stdout
    piped: bool = False
    # That stdin comes from this one command, not from a group or a loop
    direct: bool = False
    # Runs in a subshell or substitution: its cd and variables do not leak
    scope: int = 0
    # In a branch, or after && or ||: it may not run at all
    maybe: bool = False
    # After ||: it runs because the command before it failed
    fallback: bool = False


@dataclass
class Script:
    commands: list[Command] = field(default_factory=list)
    opaque: list[str] = field(default_factory=list)
    # scope -> the scope it was opened in
    parents: dict[int, int] = field(default_factory=dict)


def _plain(text: str) -> str:
    return text.replace("\1", "{").replace("\2", ",").replace("\3", "}")


def _braces(text: str) -> list[str]:
    """``a{b,c}`` as ``ab ac``. A range gives its two ends, which is enough to place a path."""
    start = text.find("\1")
    while start >= 0:
        depth, cuts = 0, [start]
        for j in range(start, len(text)):
            if text[j] == "\1":
                depth += 1
            elif text[j] == "\2" and depth == 1:
                cuts.append(j)
            elif text[j] == "\3":
                depth -= 1
                if depth == 0:
                    body = text[start + 1:j]
                    parts = [text[a + 1:b] for a, b in zip(cuts, [*cuts[1:], j])]
                    if len(parts) == 1:
                        ends = re.fullmatch(r"(-?\w+)\.\.(-?\w+)(?:\.\.-?\d+)?", body)
                        if not ends:
                            break
                        parts = [ends.group(1), ends.group(2)]
                    out: list[str] = []
                    for part in parts:
                        out += _braces(text[:start].replace("\1", "{") + part + text[j + 1:])
                        if len(out) > 256:
                            break
                    return out
        start = text.find("\1", start + 1)
    return [text]


class _Reader:
    def __init__(self, text: str, script: Script, depth: int, counter: list[int]) -> None:
        self.s = text
        self.i = 0
        self.in_parens = False
        self.script = script
        self.depth = depth
        self.counter = counter
        self.scope = counter[0]
        self.pending: list[tuple[Command, str, bool, bool]] = []

    # ── words ────────────────────────────────────────────────────────────

    def _sub(self, text: str) -> None:
        """Read nested program text (a substitution body) as commands of its own."""
        if self.depth >= _MAX_DEPTH:
            self.script.opaque.append("nested_too_deep")
            return
        self.counter[0] += 1
        self.script.parents[self.counter[0]] = self.scope
        _Reader(text, self.script, self.depth + 1, self.counter).read_list(None)

    def _paren_sub(self) -> None:
        """At the char after ``(``: read commands up to the matching ``)``."""
        if self.depth >= _MAX_DEPTH:
            self.script.opaque.append("nested_too_deep")
            self.i = len(self.s)
            return
        self.counter[0] += 1
        self.script.parents[self.counter[0]] = self.scope
        inner = _Reader(self.s, self.script, self.depth + 1, self.counter)
        inner.i = self.i
        inner.in_parens = True
        inner.read_list(")")
        self.i = inner.i

    def _arithmetic(self, start: int) -> int | None:
        """The index past ``))`` when ``((`` at ``start`` opens arithmetic, not two subshells."""
        depth, second = 0, None
        for j in range(start, len(self.s)):
            if self.s[j] == "(":
                depth += 1
            elif self.s[j] == ")":
                depth -= 1
                if depth == 1 and second is None:
                    second = j
                elif depth == 0:
                    # A command separator or a quote means commands, whatever the brackets say
                    return j + 1 if second == j - 1 and not re.search(r"[;\n\"'`]", re.sub(r"\$\([^()]*\)", "", self.s[start:j])) else None
        return None

    def _backtick(self) -> None:
        body = []
        self.i += 1
        while self.i < len(self.s) and self.s[self.i] != "`":
            if self.s[self.i] == "\\" and self.i + 1 < len(self.s) and self.s[self.i + 1] in "`\\$":
                self.i += 1
            body.append(self.s[self.i])
            self.i += 1
        if self.i >= len(self.s):
            self.script.opaque.append("unterminated")
        self.i += 1
        self._sub("".join(body))

    def _dollar(self, out: list[str]) -> bool:
        """At ``$``. Appends the expansion's marker; True when dynamic."""
        s, i = self.s, self.i
        nxt = s[i + 1] if i + 1 < len(s) else ""
        end = self._arithmetic(i + 1) if s.startswith("$((", i) else None
        if end:
            self.i = end
            self._scan_text(s[i + 3:end - 2])
            out.append("0")  # some number: it cannot move a path elsewhere
            return False
        if nxt == "(":
            self.i = i + 2
            self._paren_sub()
            body = s[i + 2:self.i - 1].strip()
            if _MKTEMP.fullmatch(body):
                out.append("/tmp/mktemp")
                return False
            if _ONE_NAME.fullmatch(body):
                out.append("0")
                return False
            if body in _FOLDER:
                out.append(_FOLDER[body])
                return True
            out.append("\0\0")
            return True
        if nxt == "{":
            depth, j = 0, i + 1
            while j < len(s):
                if s[j] == "\\":
                    j += 1
                elif s[j] == "{":
                    depth += 1
                elif s[j] == "}":
                    depth -= 1
                    if depth == 0:
                        break
                j += 1
            if j >= len(s):
                self.script.opaque.append("unterminated")
            body = s[i + 2:j]
            self.i = j + 1
            if body == "TMPDIR:-/tmp":
                out.append("\0TMPDIR\0")
                return True
            plain = re.sub(r"\\(?s:.)", "", body)
            # An odd quote means the brace that ended it may be a quoted one
            if re.search(r"[<>]\(", plain) or plain.count("'") % 2 or plain.count('"') % 2:
                self.script.opaque.append("substitution_in_expansion")
            if body.isidentifier():
                out.append(f"\0{body}\0")
            else:
                self._scan_text(body)
                out.append("\0\0")
            return True
        if nxt.isalpha() or nxt == "_":
            j = i + 1
            while j < len(s) and (s[j].isalnum() or s[j] == "_"):
                j += 1
            out.append(f"\0{s[i + 1:j]}\0")
            self.i = j
            return True
        if nxt and nxt in "#?$!":
            out.append("0")
            self.i = i + 2
            return False
        if nxt and (nxt.isdigit() or nxt in "@*-"):
            out.append("\0\0")
            self.i = i + 2
            return True
        if nxt == "[" and not re.match(r"\[[\w +*/-]*\]", s[i + 1:i + 40]):
            self.script.opaque.append("old_arithmetic")  # `$[ … ]` can hold more than a sum
        out.append("$")
        self.i = i + 1
        return False

    def _scan_text(self, text: str) -> None:
        """Find substitutions inside text that is otherwise data (heredoc, ``${…}``)."""
        r = _Reader(text, self.script, self.depth + 1, self.counter)
        r.scope = self.scope
        sink: list[str] = []
        while r.i < len(text):
            c = text[r.i]
            if c == "\\":
                r.i += 2
            elif c == "`":
                r._backtick()
            elif c == "$":
                r._dollar(sink)
            else:
                r.i += 1

    def _double_quoted(self, out: list[str]) -> bool:
        dynamic = False
        self.i += 1
        s = self.s
        while self.i < len(s):
            c = s[self.i]
            if c == '"':
                self.i += 1
                return dynamic
            if c == "\\" and self.i + 1 < len(s):
                n = s[self.i + 1]
                if n == "\n":
                    pass
                elif n in '"\\$`':
                    out.append(n)
                else:
                    out.append("\\" + n)
                self.i += 2
            elif c == "`":
                self._backtick()
                out.append("\0\0")
                dynamic = True
            elif c == "$":
                dynamic = self._dollar(out) or dynamic
            else:
                out.append(c)
                self.i += 1
        self.script.opaque.append("unterminated")
        return dynamic

    def _ansi_quoted(self, out: list[str]) -> None:
        """``$'…'``: decode the escapes that could spell a program name."""
        self.i += 2
        start = self.i
        s = self.s
        while self.i < len(s) and s[self.i] != "'":
            self.i += 2 if s[self.i] == "\\" else 1
        raw = s[start:self.i]
        if self.i >= len(s):
            self.script.opaque.append("unterminated")
        self.i += 1
        try:
            out.append(raw.encode("latin-1", "backslashreplace").decode("unicode_escape"))
        except (UnicodeDecodeError, ValueError):
            out.append(raw)

    def _read_word(self) -> Word:
        out: list[str] = []
        dynamic = quoted = glob = False
        s = self.s
        while self.i < len(s):
            c = s[self.i]
            if c == "\\":
                if self.i + 1 < len(s) and s[self.i + 1] != "\n":
                    out.append(s[self.i + 1])
                    quoted = True
                self.i += 2
            elif c == "'":
                end = s.find("'", self.i + 1)
                if end < 0:
                    self.script.opaque.append("unterminated")
                    end = len(s)
                out.append(s[self.i + 1:end])
                self.i = end + 1
                quoted = True
            elif c == '"':
                dynamic = self._double_quoted(out) or dynamic
                quoted = True
            elif s.startswith("$'", self.i):
                self._ansi_quoted(out)
                quoted = True
            elif s.startswith('$"', self.i):
                self.i += 1
            elif c == "`":
                self._backtick()
                out.append("\0\0")
                dynamic = True
            elif c == "$":
                before = len(out)
                dynamic = self._dollar(out) or dynamic
                out[before:] = [re.sub("^\0(?=\\w)", "\0!", p) for p in out[before:]]
            elif c in "<>" and self.i + 1 < len(s) and s[self.i + 1] == "(" and not out:
                self.i += 2
                self._paren_sub()
                out.append("\0\0")
                dynamic = True
            elif c == "(" and out and out[-1].endswith("="):
                # array assignment: name=( … )
                self.i += 1
                while self.i < len(s) and s[self.i] != ")":
                    if s[self.i] in " \t\n":
                        self.i += 1
                    elif s.startswith("\\\n", self.i):
                        self.i += 2
                    elif s[self.i] == "#":
                        end = s.find("\n", self.i)
                        self.i = len(s) if end < 0 else end
                    else:
                        before = self.i
                        self.read_word()
                        if self.i == before:
                            self.i += 1
                if self.i >= len(s):
                    self.script.opaque.append("unterminated")
                self.i += 1
                out.append("\0\0")
                dynamic = True
            elif c in _META:
                break
            else:
                glob = glob or c in "*?["
                # Marked, so that expand() can tell them from quoted ones
                out.append({"{": "\1", ",": "\2", "}": "\3"}.get(c, c))
                self.i += 1
        return Word("".join(out), dynamic, quoted, glob)

    def read_word(self) -> Word:
        word = self._read_word()
        word.text = _plain(word.text)
        return word

    def read_words(self) -> list[Word]:
        """One word as written, or the several that its braces expand to."""
        word = self._read_word()
        if "\1" not in word.text:
            word.text = _plain(word.text)
            return [word]
        texts = _braces(word.text)
        if len(texts) > 256:
            self.script.opaque.append("too_many_words")
        return [Word(_plain(t), word.dynamic, word.quoted, word.glob) for t in texts[:256]]

    # ── heredocs ─────────────────────────────────────────────────────────

    def _heredoc_bodies(self) -> None:
        """Just past a newline: consume the bodies queued on the line before it."""
        for cmd, delim, strip, literal in self.pending:
            lines = []
            closed = False
            while self.i < len(self.s):
                end = self.s.find("\n", self.i)
                end = len(self.s) if end < 0 else end
                line = self.s[self.i:end]
                self.i = min(end + 1, len(self.s))
                probe = line.lstrip("\t") if strip else line
                if probe == delim:
                    closed = True
                    break
                # `EOF)` closes a heredoc inside $( … ) but not inside ( … ), so it is refused
                if self.in_parens and probe.startswith(delim) and probe[len(delim):].lstrip()[:1] == ")":
                    self.script.opaque.append("heredoc_end")
                    self.i -= len(line) - len(delim) + (1 if end < len(self.s) else 0)
                    self.i += len(line) - len(probe) if strip else 0
                    closed = True
                    break
                lines.append(probe)
            body = "\n".join(lines)
            cmd.heredoc = Word(body, dynamic=not literal and "$" in body)
            if not literal:
                self._scan_text(body)
            if not closed:
                self.script.opaque.append("unterminated")
        self.pending = []

    # ── commands ─────────────────────────────────────────────────────────

    def read_list(self, closer: str | None) -> None:
        s = self.s
        cmd = Command(scope=self.scope)
        piped = False
        cases: list[str] = []  # "pattern" or "body", innermost last
        branches = 0
        after = ""
        direct = False

        def flush(next_piped: bool = False, next_after: str = "") -> None:
            nonlocal cmd, piped, after, direct
            alone = bool(cmd.words)
            if cmd.words or cmd.redirects:
                cmd.piped, cmd.direct = piped, direct
                cmd.fallback = after == "||"
                cmd.maybe = bool(after) or branches > 0 or bool(cases)
                after = next_after
                self.script.commands.append(cmd)
            piped, direct = next_piped, next_piped and alone
            cmd = Command(scope=self.scope)

        while self.i < len(s):
            c = s[self.i]
            in_test = bool(cmd.words) and cmd.words[0].text == "[[" and not cmd.words[0].quoted and cmd.words[-1].text != "]]"
            if c in " \t":  # not \r, which is part of a word in bash
                self.i += 1
            elif c == "\\" and s.startswith("\\\n", self.i):
                self.i += 2
            elif c == "#":
                end = s.find("\n", self.i)
                self.i = len(s) if end < 0 else end
            elif in_test and c in "()<>&|":
                self.i += 1
            elif cases and cases[-1] == "pattern" and c in "(|":
                self.i += 1
            elif c == "\n":
                self.i += 1
                flush()
                if self.pending:
                    self._heredoc_bodies()
            elif c == "&" and self.i + 1 < len(s) and s[self.i + 1] == ">":
                self.i += 2
                cmd.redirected = True
                op = ">"
                if self.i < len(s) and s[self.i] == ">":
                    self.i += 1
                    op = ">>"
                self._redirect(cmd, op)
            elif c in ";&":
                start = self.i
                while self.i < len(s) and s[self.i] in ";&":
                    self.i += 1
                flush(next_after="&&" if s[start:self.i] == "&&" else "")
                if cases and s.startswith((";;", ";&"), start):
                    cases[-1] = "pattern"
            elif c == "|":
                self.i += 1
                is_or = self.i < len(s) and s[self.i] == "|"
                if self.i < len(s) and s[self.i] in "|&":
                    self.i += 1
                flush(next_piped=not is_or, next_after="||" if is_or else "")
            elif c == ")":
                self.i += 1
                if cases and cases[-1] == "pattern":
                    cmd = Command(scope=self.scope)
                    cases[-1] = "body"
                    continue
                flush()
                if closer == ")":
                    if self.pending:
                        self.script.opaque.append("unterminated")
                    return
            elif c == "(":
                if cmd.words and s[self.i + 1:].lstrip()[:1] == ")":
                    # `name () { … }`: the body is read where it is defined
                    self.i = s.index(")", self.i) + 1
                    cmd = Command(scope=self.scope)
                elif s.startswith("((", self.i) and not cmd.words and self._arithmetic(self.i):
                    end = self._arithmetic(self.i) or 0
                    self._scan_text(s[self.i + 2:end - 2])
                    self.i = end
                elif cmd.words and cmd.words[0].text == "for":
                    self.i += 1
                else:
                    self.i += 1
                    self._paren_sub()
            elif c in "<>" and not (self.i + 1 < len(s) and s[self.i + 1] == "("):
                self._read_redirect(cmd)
            else:
                start = self.i
                found = self.read_words()
                word = found[0]
                if self.i == start:  # cannot advance: never loop
                    self.script.opaque.append("unreadable")
                    self.i += 1
                    continue
                if word.text.isdigit() and not word.quoted and self.i < len(s) and s[self.i] in "<>":
                    continue  # `2>`: the file descriptor of the next redirect
                if cmd.redirected and not cmd.words and not word.quoted and (word.text in _KEYWORDS or word.text in ("[[", "case", "esac", "function")):
                    self.script.opaque.append("keyword_after_redirect")  # an ordinary word to bash
                if not word.quoted and not cmd.words:
                    if word.text in _KEYWORDS:
                        branches += {"if": 1, "fi": -1}.get(word.text, 0)
                        if word.text == "time" and (flag := re.match(r"\s+-p(?=\s)", s[self.i:self.i + 40])):
                            self.i += flag.end()
                        continue
                    if word.text == "case":
                        cases.append("pattern")
                        self._skip_case_head()
                        continue
                    if word.text == "esac":
                        del cases[-1:]
                        continue
                    if word.text == "function":
                        while self.i < len(s) and s[self.i] in " \t":
                            self.i += 1
                        self.read_word()
                        continue
                cmd.words += found
        flush()
        if closer is not None or self.pending:
            self.script.opaque.append("unterminated")

    def _skip_case_head(self) -> None:
        """Past ``case``: skip ``WORD in``."""
        for _ in range(2):
            while self.i < len(self.s) and self.s[self.i] in " \t\n":
                self.i += 1
            self.read_word()

    def _redirect(self, cmd: Command, op: str) -> None:
        while self.i < len(self.s) and self.s[self.i] in " \t":
            self.i += 1
        cmd.redirects.append((op, self.read_word()))

    def _read_redirect(self, cmd: Command) -> None:
        cmd.redirected = True
        s = self.s
        if s.startswith("<<<", self.i):
            self.i += 3
            self._redirect(cmd, "<<<")
        elif s.startswith("<<", self.i):
            self.i += 2
            strip = self.i < len(s) and s[self.i] == "-"
            if strip:
                self.i += 1
            while self.i < len(s) and s[self.i] in " \t":
                self.i += 1
            delim = self.read_word()
            self.pending.append((cmd, delim.text, strip, delim.quoted))
        elif s.startswith((">&", "<&"), self.i):
            self.i += 2
            word = self.read_word()
            if word.text and not (word.text.rstrip("-").isdigit() or word.text == "-"):
                cmd.redirects.append((">", word))
        else:
            op = s[self.i]
            self.i += 1
            if self.i < len(s) and s[self.i] in ">|" or op == "<" and s[self.i:self.i + 1] == ">":
                op = ">>" if s[self.i] == ">" and op == ">" else ">"
                self.i += 1
            self._redirect(cmd, op)


def read(text: str, depth: int = 0) -> Script:
    """Every simple command in ``text``, in the order bash would meet them."""
    script = Script()
    _Reader(text, script, depth, [0]).read_list(None)
    return script

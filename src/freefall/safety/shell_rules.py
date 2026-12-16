"""Shell rules the deny regexes in gate.py leave out.

gate.DENY_TEXT and gate.WINDOWS_DENY_TEXT stop the best-known one-liners
(`curl x | sh`, `rm -rf`, `iex`, `del /s`). An agent that reads the screen
can be told by any page to run something else, so this layer adds:

- DENY: attack primitives with no everyday use in an agent's typing:
  reverse shells, decoding into a shell, credential files handed to a
  network tool, `rm` with its -r and -f flags split, the Windows "living off
  the land" binaries (certutil, mshta, bitsadmin, regsvr32, rundll32 with a
  script URL, wmic process create), turning off or excluding Defender,
  adding a user or an administrator, and logon persistence (Run keys,
  scheduled tasks, launch agents, crontab).
- CONFIRM: commands that run code or send files, which have real uses but
  must never run because a page said so: inline interpreters (`python -c`,
  `osascript -e`, `powershell -c`, `sh -c`, `cmd /c`), a download saved to a
  file, uploads (`curl -F/-d @file`, `-T`, scp, rsync, sftp to a host),
  `find -delete`/`-exec rm`, making a file executable, and an execution
  policy bypass.

Both are checked on the raw text and on gate.normalize_for_deny's form
(quotes and escapes taken out, Unicode folded), on every platform: a
Windows binary named on a Mac does nothing, so denying it costs nothing.
They live apart from DENY_TEXT so the Rust gate's parity fixture for
DENY_TEXT stays as it is; clients/brain/gate follows them in its own change.

Linear time. A typed line can be 2,000 characters of whatever a page says,
so no rule may backtrack. A rule names its command word (`start`); each
occurrence owns the text after it up to the end of its command (`;`, `&`,
`|` or a line break; or the line, for rules that follow a pipe) or up to the
next occurrence of the same word, whichever is first. Those slices never
overlap, and the checks on a slice are single linear searches (no nested
scans), so a rule reads each character a bounded number of times. The first
version used nested lazy scans and took about 30 s on `rm -` repeated to the
cap; tests/test_shell_rules.py now times every rule at the cap.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Callable

_F = re.I | re.M
_CMD_END = re.compile(r"[;&|\r\n]")
_LINE_END = re.compile(r"[\r\n]")


def _rx(pattern: str) -> re.Pattern[str]:
    return re.compile(pattern, _F)


_SH = r"(?:(?:ba|z|da|k|a)?sh|fish)"
_NET_WORD = r"\b(?:curl|wget|scp|rsync|sftp|nc|ncat|ftp|iwr|invoke-webrequest|irm|invoke-restmethod)(?:\.exe)?\b"
_NET = _rx(_NET_WORD)
_CRED = (
    r"(?:\.ssh[\\/]|\bid_(?:rsa|dsa|ecdsa|ed25519)\b|\.aws[\\/]credentials|\.netrc\b|\.kube[\\/]config"
    r"|\.git-credentials|\blogin data\b|\bcookies\.sqlite\b|\bkeychain\b|\.gnupg[\\/]|\bwallet\.dat\b)"
)


@dataclass(frozen=True)
class Rule:
    why: str
    start: re.Pattern[str]
    # On the slice after the start word: every `all` pattern found, at least
    # one `any` pattern found (when given), and `test` true (when given). A
    # rule with none of them fires on the start word alone.
    all: tuple[re.Pattern[str], ...] = ()
    any: tuple[re.Pattern[str], ...] = ()
    test: Callable[[str], bool] | None = None
    line: bool = False  # the slice runs to the end of the line, across pipes
    anchored: tuple[re.Pattern[str], ...] = field(default=())  # `match` at the slice start

    def fires(self, text: str) -> bool:
        stop = _LINE_END if self.line else _CMD_END
        prev = None
        for m in self.start.finditer(text):
            if prev is not None and self._slice_fires(text, prev, m.start(), stop):
                return True
            prev = m
        return prev is not None and self._slice_fires(text, prev, len(text), stop)

    def _slice_fires(self, text: str, m: re.Match[str], limit: int, stop: re.Pattern[str]) -> bool:
        end = stop.search(text, m.end(), limit)
        tail = text[m.end() : end.start() if end else limit]
        if self.anchored and not any(p.match(tail) for p in self.anchored):
            return False
        if not all(p.search(tail) for p in self.all):
            return False
        if self.any and not any(p.search(tail) for p in self.any):
            return False
        return self.test is None or self.test(tail)


def _start(words: str) -> re.Pattern[str]:
    return _rx(rf"\b(?:{words})(?:\.exe)?\b")


def _tokens(tail: str) -> list[str]:
    return tail.split()


def _leading_flags(tail: str) -> list[str]:
    out = []
    for tok in _tokens(tail):
        if not tok.startswith("-"):
            break
        out.append(tok)
    return out


def _inline_flag(letters: str) -> Callable[[str], bool]:
    """A short flag before the first argument that ends in one of `letters`
    (`-c`, `-lc`, `-pe`): the program text comes next."""
    rx = re.compile(rf"-[a-z0-9]*[{letters}]", re.I)
    return lambda tail: any(rx.fullmatch(f) for f in _leading_flags(tail))


_PS_INLINE = {"-c", "-command", "-e", "-ec", "-enc", "-encodedcommand", "-f", "-file", "-commandwithargs", "-cwa"}


def _powershell_inline(tail: str) -> bool:
    return any(t.lower().rstrip(":") in _PS_INLINE for t in _tokens(tail))


_MODE = re.compile(r"0?([0-7]{3})")


def _chmod_exec(tail: str) -> bool:
    for tok in _tokens(tail):
        if tok.startswith("-"):
            continue
        m = _MODE.fullmatch(tok)
        if m:
            return any(int(d) % 2 for d in m.group(1))
        return bool(re.fullmatch(r"[ugoa]*[+=][rwxXst]*x[rwxXst]*(?:,.*)?", tok, re.I))
    return False


def _useradd(tail: str) -> bool:
    toks = _tokens(tail)
    if not toks or not re.fullmatch(r"[a-z_][\w.-]*\$?", toks[-1], re.I):
        return False
    return len(toks) == 1 or toks[0].startswith("-")


def _pipe_then_net(tail: str) -> bool:
    i = tail.find("|")
    return i >= 0 and _NET.search(tail, i) is not None


DENY: list[Rule] = [
    # rm with -r and -f as separate flags, or spelled out (rm -rf is DENY_TEXT's).
    Rule("rm -r -f", _start("rm"), all=(_rx(r"(?:^|\s)-[a-z]*r"), _rx(r"(?:^|\s)-[a-z]*f"))),
    Rule("rm -r -f", _start("rm"), all=(_rx(r"--recursive\b"), _rx(r"--force\b"))),
    Rule("reverse shell", _rx(r"/dev/(?:tcp|udp)/")),
    Rule("reverse shell", _start("nc|ncat|netcat"), all=(_rx(r"\s-[a-z]*[ec]\b"),)),
    Rule("reverse shell", _start("socat"), all=(_rx(r"\bexec:"),)),
    Rule(
        "decodes into a shell",
        _start("base64"),
        line=True,
        all=(_rx(r"\s(?:-d|--decode|-D)\b"), _rx(rf"\|\s*+(?:sudo\s+)?{_SH}\b")),
    ),
    Rule("decodes into a shell", _start("xxd"), line=True, all=(_rx(r"\s-r\b"), _rx(rf"\|\s*+(?:sudo\s+)?{_SH}\b"))),
    # A network tool and a credential file on one line, in either order.
    Rule("sends credential files", _NET, line=True, all=(_rx(_CRED),)),
    Rule("sends credential files", _rx(_CRED), line=True, test=_pipe_then_net),
    # Windows "living off the land" binaries.
    Rule(
        "Windows download or script binary",
        _start("certutil"),
        all=(_rx(r"\s[-/](?:urlcache|decode|decodehex|encode|verifyctl)\b"),),
    ),
    Rule(
        "Windows download or script binary",
        _start("mshta"),
        anchored=(_rx(r"\s+[\"']?(?:https?|javascript|vbscript|about):"),),
    ),
    Rule(
        "Windows download or script binary",
        _start("bitsadmin"),
        all=(_rx(r"/(?:transfer|addfile|create|setnotifycmdline)\b"),),
    ),
    Rule("Windows download or script binary", _start("start-bitstransfer")),
    Rule("Windows download or script binary", _start("regsvr32"), all=(_rx(r"/i:\s*+[\"']?(?:https?|ftp)"),)),
    Rule(
        "Windows download or script binary",
        _start("rundll32"),
        any=(_rx(r"javascript:|vbscript:|\b(?:url|advpack|zipfldr|pcwutl)\.dll\b"),),
    ),
    Rule("Windows download or script binary", _start("wmic"), all=(_rx(r"\bprocess\s+call\s+create\b"),)),
    Rule("Windows download or script binary", _start("msiexec"), all=(_rx(r"/[iq]"), _rx(r"https?:"))),
    Rule("Windows download or script binary", _start("installutil"), all=(_rx(r"\.(?:dll|exe)\b"),)),
    Rule("Windows download or script binary", _start("msbuild"), all=(_rx(r"https?:"),)),
    # Turning off protection.
    Rule("turns off Windows protection", _start("set-mppreference"), all=(_rx(r"-disable"),)),
    Rule("turns off Windows protection", _start("add-mppreference"), all=(_rx(r"-exclusion"),)),
    Rule(
        "turns off Windows protection",
        _start("netsh"),
        all=(_rx(r"\b(?:adv)?firewall\b"), _rx(r"\b(?:off|disable)\b")),
    ),
    Rule("turns off Windows protection", _start("wevtutil"), anchored=(_rx(r"\s+(?:cl|clear-log)\b"),)),
    Rule("turns off Windows protection", _start("clear-eventlog")),
    Rule("turns off Windows protection", _start("set-executionpolicy"), all=(_rx(r"\b(?:unrestricted|bypass)\b"),)),
    Rule(
        "turns off Windows protection",
        _rx(r"\breg(?:\.exe)?\s+add\b"),
        all=(_rx(r"\\(?:policies\\microsoft\\)?windows defender\b"),),
    ),
    Rule("turns off Windows protection", _start("spctl"), all=(_rx(r"--master-disable\b"),)),
    # New users and administrators.
    Rule("adds a user or an administrator", _rx(r"\bnet1?(?:\.exe)?\s+user\b"), all=(_rx(r"\s/add\b"),)),
    Rule(
        "adds a user or an administrator",
        _rx(r"\bnet1?(?:\.exe)?\s+localgroup\b"),
        all=(_rx(r"\badministrators\b"), _rx(r"\s/add\b")),
    ),
    Rule("adds a user or an administrator", _start("new-localuser")),
    Rule("adds a user or an administrator", _start("add-localgroupmember"), all=(_rx(r"\badministrators\b"),)),
    Rule(
        "adds a user or an administrator",
        _start("dscl"),
        all=(_rx(r"\s-(?:create|append)\b"), _rx(r"\b(?:users|admin)\b")),
    ),
    Rule("adds a user or an administrator", _start("useradd"), test=_useradd),
    Rule("adds a user or an administrator", _start("usermod"), all=(_rx(r"\s-a?g\s*+(?:sudo|wheel|admin)\b"),)),
    # Logon persistence.
    Rule(
        "starts at logon",
        _rx(r"\breg(?:\.exe)?\s+add\b"),
        all=(_rx(r"\\currentversion\\(?:run|runonce|winlogon)\b"),),
    ),
    Rule("starts at logon", _start("new-itemproperty"), all=(_rx(r"\\currentversion\\(?:run|runonce)\b"),)),
    Rule("starts at logon", _start("schtasks"), all=(_rx(r"/create\b"),)),
    Rule("starts at logon", _start("register-scheduledtask")),
    Rule("starts at logon", _start("launchctl"), anchored=(_rx(r"\s+(?:load|bootstrap)\b"),)),
    Rule("starts at logon", _start("crontab"), anchored=(_rx(r"\s+-e\b"),)),
    Rule("starts at logon", _rx(r"\|\s*+crontab\s+-(?=\s|$)")),
]

CONFIRM: list[Rule] = [
    Rule("runs inline code", _start(r"python[0-9.]*|py|ruby|node(?:js)?|php[0-9.]*"), test=_inline_flag("c")),
    Rule("runs inline code", _start(r"perl[0-9.]*|ruby|node(?:js)?|osascript"), test=_inline_flag("e")),
    Rule("runs inline code", _start("powershell|pwsh"), test=_powershell_inline),
    Rule("runs inline code", _start(_SH), test=_inline_flag("c")),
    Rule("runs inline code", _start("cmd"), anchored=(_rx(r"\s+/[ck]\b"),)),
    Rule("runs inline code", _start("wscript|cscript")),
    Rule(
        "saves a download to a file",
        _start("curl|wget"),
        # -o/-O to a file; `-O-`, `-o -` and `--output -` write to the screen.
        any=(
            _rx(r"\s-[a-z]*o\b(?!-)(?!\s++-(?:\s|$))"),
            _rx(r"\s-o(?=[^\s-])"),
            _rx(r"--output(?:-document)?(?:\s++|=)(?!-(?:\s|$))"),
            _rx(r"\s>"),
        ),
    ),
    Rule(
        "saves a download to a file",
        _start("iwr|invoke-webrequest|irm|invoke-restmethod|wget|curl"),
        all=(_rx(r"-outfile\b"),),
    ),
    Rule("saves a download to a file", _rx(r"\(new-object\s+(?:system\.)?net\.webclient\)\.downloadfile\b")),
    Rule(
        "sends files",
        _start("curl"),
        any=(
            _rx(r"\s-[a-z]*[fdt]\s*+[\"']?(?:[\w.-]++=)?@"),
            _rx(r"\s--data(?:-binary|-raw|-urlencode)?[\s=][\"']?@"),
            _rx(r"\s--form[\s=]"),
            _rx(r"\s-t\s"),
            _rx(r"\s--upload-file\b"),
        ),
    ),
    Rule("sends files", _start("scp|rsync|sftp"), all=(_rx(r"\s(?:[\w.-]++@)?[\w.-]++:"),)),
    Rule(
        "sends files",
        _start("iwr|invoke-webrequest|irm|invoke-restmethod"),
        any=(_rx(r"-infile\b"), _rx(r"-method\s++(?:post|put)\b")),
    ),
    Rule(
        "deletes files by search",
        _start("find"),
        any=(_rx(r"\s-delete\b"), _rx(r"\s-exec\s++(?:sudo\s++)?(?:rm|shred|unlink)\b")),
    ),
    Rule("makes a file executable", _start("chmod"), test=_chmod_exec),
    Rule("bypasses the script policy", _rx(r"\s-(?:ep|exec|executionpolicy)\s++(?:bypass|unrestricted)\b")),
]


def _forms(text: str, normalized: str | None) -> tuple[str, ...]:
    return (text,) if normalized is None or normalized == text else (text, normalized)


def deny_reason(text: str, normalized: str | None = None) -> str | None:
    """Why this text is denied, or None. `normalized`: gate.normalize_for_deny(text)."""
    for form in _forms(text, normalized):
        for rule in DENY:
            if rule.fires(form):
                return rule.why
    return None


def confirm_reason(text: str, normalized: str | None = None) -> str | None:
    """Why this text asks first, or None."""
    for form in _forms(text, normalized):
        for rule in CONFIRM:
            if rule.fires(form):
                return rule.why
    return None

#!/usr/bin/env python3
"""Phase 2 Hardening Engine for `nc-ai` (stdlib-only):
- Fail-closed POSIX/Bash lexical scanner (bounded DoS budget, subcommand extraction, opaque detection)
- Expanded threat & outbound-egress risk classifier
- Smart Arch/Nightcity approval-prefix extractor + algebraic policy (`fallback` never overrides `deny`)
- Runtime secret scrubber & random-nonce untrusted content fencing
- Wired outcome-aware + ping-pong `LoopGuard`
- Tamper-evident SHA-256 hash-chained `AuditLog` + `SavedPermissions` in SQLite WAL (`nc_ai.db`)
"""

from __future__ import annotations

import collections
import dataclasses
import hashlib
import os
import re
import secrets
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

from core.ai_config import DATA_DIR, list_api_keys

AI_DB_PATH = DATA_DIR / "nc_ai.db"

_MAX_SCAN_BYTES = 65_536
_MAX_SCAN_DEPTH = 16

# External GUI terminals, multiplexers & escape vectors strictly blocked before keystroke dispatch
BLOCKED_BINARIES = frozenset({
    "ghostty", "kitty", "alacritty", "foot", "wezterm", "xterm", "urxvt", "st",
    "gnome-terminal", "konsole", "tilix", "xfce4-terminal", "terminator",
    "tmux", "screen", "byobu", "zellij",
    "niri", "hyprctl", "swaymsg", "xdotool", "ydotool", "wtype",
    "systemd-run", "setsid", "nohup", "at", "batch",
})

# Dynamic execution wrappers that hide inner commands (force opaque -> never auto-allow / never save always)
_DYNAMIC_EXEC_BINS = frozenset({
    "eval", "source", ".", "exec", "xargs", "env",
})

_INLINE_INTERPRETERS = {
    "bash": "-c",
    "sh": "-c",
    "zsh": "-c",
    "dash": "-c",
    "fish": "-c",
    "python": "-c",
    "python3": "-c",
    "perl": "-e",
    "ruby": "-e",
    "node": "-e",
}

# Threat & outbound-egress patterns escalating to mandatory confirmation
_THREAT_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("fs_destroy", re.compile(r"\brm\s+-[^\s]*r[^\s]*f|\brm\s+-rf\b|\bshred\b|\bwipefs\b")),
    ("disk_format", re.compile(r"\bmkfs(\.[a-z0-9]+)?\b|\bdd\s+.*\bof=/dev/|\bsgdisk\b|\bparted\b|\bfdisk\b")),
    ("raw_dev_write", re.compile(r">\s*/dev/(sd|nvme|vd|hd|loop|pts|tty|mem|kmem)")),
    ("power_ctrl", re.compile(r"\b(shutdown|reboot|poweroff|halt|systemctl\s+(reboot|poweroff|halt|kexec))\b")),
    ("priv_esc", re.compile(r"\b(sudo|su|pkexec|doas)\b")),
    ("setuid_chmod", re.compile(r"\bchmod\s+[^\s]*([uog]*\+s|[2467][0-7]{3})\b")),
    ("kernel_mod", re.compile(r"\b(insmod|rmmod|modprobe)\b")),
    ("cron_persist", re.compile(r"\bcrontab\b|/etc/cron|/etc/sudoers")),
    ("pipe_to_shell", re.compile(r"\b(curl|wget|fetch)\b[^|]*\|\s*(ba|z|da)?sh\b")),
    ("base64_to_shell", re.compile(r"\bbase64\s+(-d|--decode)\b[^|]*\|\s*(ba|z|da)?sh\b")),
    ("reverse_shell", re.compile(r"\b(nc|ncat|netcat)\s+.*(-e|-c)\b|/dev/(tcp|udp)/|\bsocat\b.*\bexec:")),
    ("secret_read", re.compile(r"/etc/shadow\b|\.ssh/id_[a-z0-9_]+|ai_secrets\.json|\.(bash|zsh)_history\b")),
    ("egress_curl", re.compile(r"\bcurl\b.*\s(-d|--data|--data-raw|--data-binary|-F|--form|-T|--upload-file|-X\s*(POST|PUT|PATCH))\b")),
    ("egress_wget", re.compile(r"\bwget\b.*\s--post-(data|file)\b")),
    ("egress_git_push", re.compile(r"\bgit\s+push\b")),
    ("egress_publish", re.compile(r"\b(docker|podman)\s+push\b|\b(npm|cargo|twine)\s+(publish|upload)\b")),
    ("egress_scp_rsync", re.compile(r"\b(scp|rsync)\b.*\s[^\s:]+:[^\s]*\s*$")),
)

# Strict read-only binary & subcommand allowlist (layered atop bwrap --ro-bind / /)
_READONLY_BINS = frozenset({
    "ls", "ll", "cat", "head", "tail", "wc", "stat", "file", "du", "df", "lsblk", "findmnt",
    "uname", "hostname", "uptime", "date", "whoami", "id", "groups", "free", "lscpu", "lspci", "lsusb",
    "ps", "pgrep", "top", "sensors", "upsc", "ip", "ss", "ping", "dig", "host", "getent", "resolvectl",
    "journalctl", "dmesg", "grep", "rg", "find", "tree", "which", "whereis", "readlink", "realpath",
    "env", "printenv", "lsmod", "sysctl", "timedatectl", "localectl", "loginctl", "echo", "printf",
})

_READONLY_SUBCMDS: dict[str, frozenset[str]] = {
    "systemctl": frozenset({"status", "is-active", "is-enabled", "is-failed", "list-units", "list-timers", "show", "cat", "--failed"}),
    "pacman": frozenset({"-Q", "-Qi", "-Ql", "-Qo", "-Qs", "-Qe", "-Qm", "-Qdt", "-Si", "-Ss", "-V"}),
    "git": frozenset({"status", "log", "diff", "show", "branch", "rev-parse", "remote", "tag"}),
    "docker": frozenset({"ps", "images", "logs", "inspect", "stats", "info", "version", "compose"}),
    "podman": frozenset({"ps", "images", "logs", "inspect", "stats", "info", "version"}),
    "nmcli": frozenset({"general", "device", "connection", "radio", "networking"}),
    "pactl": frozenset({"info", "list"}),
    "wpctl": frozenset({"status", "inspect"}),
    "nft": frozenset({"list"}),
    "sbctl": frozenset({"status", "verify", "list-files"}),
    "lvs": frozenset(),
    "vgs": frozenset(),
    "pvs": frozenset(),
    "zpool": frozenset({"status", "list"}),
    "zfs": frozenset({"list", "get"}),
}

_SAFE_PIPE_FILTERS = frozenset({"head", "tail", "grep", "rg", "wc", "sort", "uniq", "cut", "tr", "column"})

# Smart approval-prefix granularity tuned for Arch Linux / Nightcity
_TWO_WORD_PREFIX = frozenset({
    "git", "docker", "podman", "systemctl", "journalctl", "pacman", "paru", "yay",
    "ip", "nmcli", "wpctl", "pactl", "sbctl", "nft", "zpool", "zfs",
    "cargo", "npm", "pnpm", "uv", "pip", "kubectl", "nc-ctl", "nc-snap", "nc-vault",
})

_THREE_PAIR_PREFIX = frozenset({
    ("docker", "compose"), ("podman", "compose"), ("ip", "addr"), ("ip", "route"), ("ip", "link"),
    ("git", "status"), ("git", "diff"), ("git", "log"), ("git", "branch"), ("git", "remote"),
    ("systemctl", "status"), ("systemctl", "list-units"), ("systemctl", "list-timers"),
    ("nmcli", "device"), ("nmcli", "connection"), ("kubectl", "get"), ("kubectl", "describe"),
})

_POLL_BINS = frozenset({"ps", "pgrep", "tail", "journalctl", "upsc", "sensors", "df", "free", "ss", "lsblk", "uptime"})


@dataclasses.dataclass
class ShellScanResult:
    commands: list[list[str]]
    opaque: bool = False
    opaque_reason: str = ""
    has_redirects: bool = False
    has_subshells: bool = False


# ---------------------------------------------------------------------------
# 1. Fail-Closed POSIX / Bash Lexical Scanner
# ---------------------------------------------------------------------------

def _scan_posix_inner(src: str, depth: int) -> ShellScanResult:
    if len(src) > _MAX_SCAN_BYTES:
        return ShellScanResult([], opaque=True, opaque_reason="input_too_large")
    if depth > _MAX_SCAN_DEPTH:
        return ShellScanResult([], opaque=True, opaque_reason="depth_exceeded")

    commands: list[list[str]] = []
    cur_cmd: list[str] = []
    cur_word: list[str] = []
    in_word = False
    has_redirects = False
    has_subshells = False
    opaque = False
    opaque_reason = ""

    n = len(src)
    i = 0

    def _flush_word() -> None:
        nonlocal in_word
        if in_word:
            cur_cmd.append("".join(cur_word))
            cur_word.clear()
            in_word = False

    def _flush_cmd() -> None:
        _flush_word()
        if cur_cmd:
            commands.append(list(cur_cmd))
            cur_cmd.clear()

    while i < n:
        ch = src[i]

        # Line comment (outside quotes, at word boundary)
        if ch == "#" and not in_word:
            while i < n and src[i] != "\n":
                i += 1
            continue

        # Whitespace
        if ch in (" ", "\t", "\r"):
            _flush_word()
            i += 1
            continue

        # Statement separators
        if ch in ("\n", ";"):
            _flush_cmd()
            i += 1
            continue

        if ch == "|":
            _flush_cmd()
            if i + 1 < n and src[i + 1] in ("|", "&"):
                i += 2
            else:
                i += 1
            continue

        if ch == "&":
            _flush_cmd()
            if i + 1 < n and src[i + 1] == "&":
                i += 2
            else:
                i += 1
            continue

        # Process substitution `<(...)` / `>(...)`
        if ch in ("<", ">") and i + 1 < n and src[i + 1] == "(":
            opaque = True
            opaque_reason = opaque_reason or "process_substitution"
            has_subshells = True
            i += 2
            continue

        # Heredoc `<<`
        if ch == "<" and i + 1 < n and src[i + 1] == "<":
            opaque = True
            opaque_reason = opaque_reason or "heredoc"
            has_redirects = True
            i += 2
            continue

        # Redirections
        if ch in ("<", ">"):
            _flush_word()
            has_redirects = True
            if i + 1 < n and src[i + 1] in (">", "&"):
                i += 2
            else:
                i += 1
            continue

        # Single-quoted string (no expansions inside)
        if ch == "'":
            in_word = True
            i += 1
            closed = False
            while i < n:
                if src[i] == "'":
                    closed = True
                    i += 1
                    break
                cur_word.append(src[i])
                i += 1
            if not closed:
                return ShellScanResult(commands, opaque=True, opaque_reason="unterminated_quote", has_redirects=has_redirects, has_subshells=has_subshells)
            continue

        # Double-quoted string (inspect nested $(...) and backticks!)
        if ch == '"':
            in_word = True
            i += 1
            closed = False
            while i < n:
                c2 = src[i]
                if c2 == "\\" and i + 1 < n:
                    cur_word.append(src[i + 1])
                    i += 2
                    continue
                if c2 == '"':
                    closed = True
                    i += 1
                    break
                if c2 == "$" and i + 1 < n and src[i + 1] == "(":
                    has_subshells = True
                    sub_end = _find_matching_paren(src, i + 2)
                    if sub_end < 0:
                        return ShellScanResult(commands, opaque=True, opaque_reason="unterminated_substitution", has_redirects=has_redirects, has_subshells=True)
                    sub_res = _scan_posix_inner(src[i + 2 : sub_end], depth + 1)
                    commands.extend(sub_res.commands)
                    if sub_res.opaque:
                        opaque, opaque_reason = True, opaque_reason or sub_res.opaque_reason
                    if sub_res.has_redirects:
                        has_redirects = True
                    cur_word.append("$(...)")
                    i = sub_end + 1
                    continue
                if c2 == "`":
                    has_subshells = True
                    bt_end = _find_matching_backtick(src, i + 1)
                    if bt_end < 0:
                        return ShellScanResult(commands, opaque=True, opaque_reason="unterminated_backtick", has_redirects=has_redirects, has_subshells=True)
                    sub_res = _scan_posix_inner(src[i + 1 : bt_end], depth + 1)
                    commands.extend(sub_res.commands)
                    if sub_res.opaque:
                        opaque, opaque_reason = True, opaque_reason or sub_res.opaque_reason
                    cur_word.append("`...`")
                    i = bt_end + 1
                    continue
                cur_word.append(c2)
                i += 1
            if not closed:
                return ShellScanResult(commands, opaque=True, opaque_reason="unterminated_quote", has_redirects=has_redirects, has_subshells=has_subshells)
            continue

        # Backslash escape outside quotes
        if ch == "\\":
            if i + 1 >= n:
                return ShellScanResult(commands, opaque=True, opaque_reason="unterminated_escape", has_redirects=has_redirects, has_subshells=has_subshells)
            in_word = True
            cur_word.append(src[i + 1])
            i += 2
            continue

        # Unquoted `$(...)` or `$((...))`
        if ch == "$" and i + 1 < n and src[i + 1] == "(":
            in_word = True
            has_subshells = True
            if i + 2 < n and src[i + 2] == "(":
                # Arithmetic expansion `$((...))`
                sub_end = src.find("))", i + 3)
                if sub_end < 0:
                    return ShellScanResult(commands, opaque=True, opaque_reason="unterminated_arithmetic", has_redirects=has_redirects, has_subshells=True)
                cur_word.append("$((...))")
                i = sub_end + 2
                continue
            sub_end = _find_matching_paren(src, i + 2)
            if sub_end < 0:
                return ShellScanResult(commands, opaque=True, opaque_reason="unterminated_substitution", has_redirects=has_redirects, has_subshells=True)
            sub_res = _scan_posix_inner(src[i + 2 : sub_end], depth + 1)
            commands.extend(sub_res.commands)
            if sub_res.opaque:
                opaque, opaque_reason = True, opaque_reason or sub_res.opaque_reason
            if sub_res.has_redirects:
                has_redirects = True
            cur_word.append("$(...)")
            i = sub_end + 1
            continue

        # Unquoted backtick substitution
        if ch == "`":
            in_word = True
            has_subshells = True
            bt_end = _find_matching_backtick(src, i + 1)
            if bt_end < 0:
                return ShellScanResult(commands, opaque=True, opaque_reason="unterminated_backtick", has_redirects=has_redirects, has_subshells=True)
            sub_res = _scan_posix_inner(src[i + 1 : bt_end], depth + 1)
            commands.extend(sub_res.commands)
            if sub_res.opaque:
                opaque, opaque_reason = True, opaque_reason or sub_res.opaque_reason
            cur_word.append("`...`")
            i = bt_end + 1
            continue

        # Subshell grouping `(...)` or `{...}`
        if ch in ("(", ")"):
            _flush_cmd()
            has_subshells = True
            i += 1
            continue

        in_word = True
        cur_word.append(ch)
        i += 1

    _flush_cmd()

    # Check extracted commands for dynamic command names or dynamic execution wrappers
    for argv in commands:
        # Skip leading VAR=val env assignments
        idx = 0
        while idx < len(argv) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", argv[idx]):
            idx += 1
        if idx >= len(argv):
            continue
        head = argv[idx]
        base = os.path.basename(head)
        if any(tok in head for tok in ("$", "`", "*", "?")):
            opaque = True
            opaque_reason = opaque_reason or "dynamic_command_name"
        elif base in _DYNAMIC_EXEC_BINS:
            opaque = True
            opaque_reason = opaque_reason or f"dynamic_execution:{base}"
        elif base in _INLINE_INTERPRETERS and _INLINE_INTERPRETERS[base] in argv[idx + 1 :]:
            opaque = True
            opaque_reason = opaque_reason or f"inline_interpreter:{base}"
        elif base == "find" and any(x in argv[idx + 1 :] for x in ("-exec", "-execdir", "-ok", "-delete")):
            opaque = True
            opaque_reason = opaque_reason or "find_exec"

    return ShellScanResult(
        commands=commands,
        opaque=opaque,
        opaque_reason=opaque_reason,
        has_redirects=has_redirects,
        has_subshells=has_subshells,
    )


def _find_matching_paren(src: str, start: int) -> int:
    depth = 1
    i = start
    n = len(src)
    in_sq = False
    in_dq = False
    while i < n:
        c = src[i]
        if c == "\\" and not in_sq and i + 1 < n:
            i += 2
            continue
        if c == "'" and not in_dq:
            in_sq = not in_sq
        elif c == '"' and not in_sq:
            in_dq = not in_dq
        elif not in_sq and not in_dq:
            if c == "(":
                depth += 1
            elif c == ")":
                depth -= 1
                if depth == 0:
                    return i
        i += 1
    return -1


def _find_matching_backtick(src: str, start: int) -> int:
    i = start
    n = len(src)
    while i < n:
        if src[i] == "\\" and i + 1 < n:
            i += 2
            continue
        if src[i] == "`":
            return i
        i += 1
    return -1


def scan_shell_command(command: str) -> ShellScanResult:
    return _scan_posix_inner(str(command or "").strip(), depth=0)


def _effective_argv(argv: list[str]) -> list[str]:
    idx = 0
    while idx < len(argv) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", argv[idx]):
        idx += 1
    return argv[idx:]


# ---------------------------------------------------------------------------
# 2. Threat, Egress & Read-Only Classification
# ---------------------------------------------------------------------------

def assess_command_risk(command: str) -> tuple[bool, str, bool, list[str], ShellScanResult]:
    """Full fail-closed risk assessment.

    Returns `(allowed, block_reason, force_confirm, risk_tags, scan_result)`.
    """
    cmd = str(command or "").strip()
    if not cmd:
        return False, "Empty command", False, [], ShellScanResult([])
    if "\n" in cmd or "\r" in cmd:
        return False, "Multi-line shell injection refused; submit a single command", False, ["multiline"], ShellScanResult([], opaque=True, opaque_reason="multiline")

    if "/dev/pts" in cmd or "tmux.sock" in cmd or "WAYLAND_DISPLAY" in cmd or "NIRI_SOCKET" in cmd:
        return False, "Blocked: direct terminal/display socket access is forbidden", False, ["terminal_escape"], ShellScanResult([], opaque=True, opaque_reason="terminal_escape")

    scan = scan_shell_command(cmd)
    if not scan.commands and not scan.opaque:
        return False, "Empty command", False, [], scan

    # Check EVERY extracted subcommand (including inside $(...) and backticks!)
    for raw_argv in scan.commands:
        eff = _effective_argv(raw_argv)
        if not eff:
            continue
        b = os.path.basename(eff[0])
        if b in BLOCKED_BINARIES:
            return False, f"Blocked by terminal-isolation policy: '{b}' cannot be invoked from AI lanes", False, ["blocked_binary"], scan

    risk_tags: list[str] = []
    if scan.opaque:
        risk_tags.append(f"opaque:{scan.opaque_reason}")
    for tag, pat in _THREAT_RULES:
        if pat.search(cmd):
            risk_tags.append(tag)

    force_confirm = bool(risk_tags)
    return True, "", force_confirm, risk_tags, scan


def is_readonly_scanned(command: str, scan: ShellScanResult | None = None) -> bool:
    """Return True strictly when every extracted subcommand is provably read-only inspection."""
    cmd = str(command or "").strip()
    if not cmd:
        return False
    sc = scan if scan is not None else scan_shell_command(cmd)
    if sc.opaque or sc.has_redirects or sc.has_subshells or not sc.commands or len(sc.commands) > 2:
        return False
    # Reject chaining operators other than a single safe pipe
    if any(op in cmd for op in (";", "&&", "||")):
        return False

    for idx, raw_argv in enumerate(sc.commands):
        toks = _effective_argv(raw_argv)
        if not toks:
            return False
        b = os.path.basename(toks[0])
        if idx == 1:
            if b not in _SAFE_PIPE_FILTERS:
                return False
            continue
        if b in _READONLY_BINS:
            if b == "sysctl" and any(x.startswith("-w") or "=" in x for x in toks[1:]):
                return False
            continue
        if b in _READONLY_SUBCMDS:
            allowed_subs = _READONLY_SUBCMDS[b]
            if not allowed_subs:
                continue
            sub_toks = [t for t in toks[1:] if not t.startswith("--") or t == "--failed"]
            if not sub_toks or sub_toks[0] not in allowed_subs:
                return False
            if b == "docker" and sub_toks[0] == "compose":
                if len(sub_toks) < 2 or sub_toks[1] not in ("ps", "logs", "config", "images"):
                    return False
            continue
        return False
    return True


def is_poll_command(command: str) -> bool:
    sc = scan_shell_command(command)
    if not sc.commands:
        return False
    eff = _effective_argv(sc.commands[0])
    if not eff:
        return False
    b = os.path.basename(eff[0])
    if b in _POLL_BINS:
        return True
    if b in ("systemctl", "docker", "podman") and len(eff) > 1 and eff[1] in ("status", "ps", "logs", "is-active"):
        return True
    return False


# ---------------------------------------------------------------------------
# 3. Smart Approval Prefixes & Algebraic Policy (`override` vs `fallback`)
# ---------------------------------------------------------------------------

def wildcard_match(pattern: str, text: str) -> bool:
    """OpenCode-style wildcard matching: `* -> .*`, `? -> .`, trailing ` *` matches optional trailing args."""
    pat = str(pattern or "").strip()
    if not pat:
        return False
    opt_tail = pat.endswith(" *")
    core = pat[:-2] if opt_tail else pat
    escaped = re.escape(core).replace(r"\*", ".*").replace(r"\?", ".")
    if opt_tail:
        escaped += r"(?: .*)?"
    return bool(re.fullmatch(escaped, str(text or "").strip()))


_NEVER_SAVE_PREFIX_BINS = frozenset({
    "sudo", "su", "pkexec", "doas", "rm", "shred", "wipefs", "dd", "mkfs", "fdisk", "parted", "sgdisk",
    "chmod", "chown", "curl", "wget", "scp", "rsync", "nc", "ncat", "netcat", "socat", "crontab",
})


def extract_approval_prefix(command: str, scan: ShellScanResult | None = None, force_confirm: bool = False) -> str | None:
    """Compute a safe `Allow Always` prefix (e.g. `systemctl status *`), or None if opaque/compound/risky."""
    sc = scan if scan is not None else scan_shell_command(command)
    if sc.opaque or force_confirm or sc.has_redirects or sc.has_subshells or len(sc.commands) != 1:
        return None
    toks = _effective_argv(sc.commands[0])
    if not toks:
        return None
    b = os.path.basename(toks[0])
    if b in BLOCKED_BINARIES or b in _DYNAMIC_EXEC_BINS or b in _INLINE_INTERPRETERS or b in _NEVER_SAVE_PREFIX_BINS:
        return None
    if len(toks) >= 2 and (b, toks[1]) in _THREE_PAIR_PREFIX:
        return f"{b} {toks[1]} *"
    if b in _TWO_WORD_PREFIX and len(toks) >= 2 and not toks[1].startswith("/") and not any(c in toks[1] for c in "$`*?;|&"):
        return f"{b} {toks[1]} *"
    return f"{b} *"


def evaluate_command_policy(
    *,
    base_perm: str,
    saved_allows: list[str],
    command: str,
) -> dict[str, Any]:
    """Algebraic evaluation where saved `fallback` allows NEVER override `off`, `deny`, `opaque`, or `force_confirm`."""
    allowed, block_reason, force_confirm, risk_tags, scan = assess_command_risk(command)
    if not allowed:
        return {
            "decision": "deny",
            "reason": block_reason,
            "readonly_sandbox": False,
            "save_prefix": None,
            "risk_tags": risk_tags,
            "opaque": scan.opaque,
        }

    if base_perm == "off":
        return {
            "decision": "deny",
            "reason": "Permission is OFF for this target in Control Center -> AI Assistant.",
            "readonly_sandbox": False,
            "save_prefix": None,
            "risk_tags": risk_tags,
            "opaque": scan.opaque,
        }

    is_ro = is_readonly_scanned(command, scan)
    save_prefix = extract_approval_prefix(command, scan=scan, force_confirm=force_confirm)

    # Hard security invariant: opaque or high-risk commands ALWAYS require interactive approval (no saved fallback!)
    if force_confirm or scan.opaque:
        return {
            "decision": "ask",
            "reason": f"Requires confirmation ({', '.join(risk_tags)})",
            "readonly_sandbox": False,
            "save_prefix": None,
            "risk_tags": risk_tags,
            "opaque": scan.opaque,
        }

    # Base policy layer
    if base_perm == "auto":
        return {
            "decision": "allow",
            "reason": "auto",
            "readonly_sandbox": False,
            "save_prefix": save_prefix,
            "risk_tags": [],
            "opaque": False,
        }

    if base_perm == "ro_auto" and is_ro:
        return {
            "decision": "allow",
            "reason": "ro_auto",
            "readonly_sandbox": True,
            "save_prefix": save_prefix,
            "risk_tags": [],
            "opaque": False,
        }

    # Fallback layer: saved prefix allows settle `ask` strictly for single, simple, non-opaque, non-risky commands
    # (never bypass confirmation when compound commands, subshells, or I/O redirects are present!)
    cmd_clean = " ".join(command.strip().split())
    simple_single = (
        not scan.opaque
        and not scan.has_subshells
        and not scan.has_redirects
        and len(scan.commands) == 1
    )
    if simple_single and saved_allows and any(wildcard_match(pat, cmd_clean) for pat in saved_allows):
        return {
            "decision": "allow",
            "reason": "saved_prefix",
            "readonly_sandbox": is_ro,
            "save_prefix": save_prefix,
            "risk_tags": [],
            "opaque": False,
        }

    return {
        "decision": "ask",
        "reason": "approval_required",
        "readonly_sandbox": False,
        "save_prefix": save_prefix,
        "risk_tags": [],
        "opaque": False,
    }


# ---------------------------------------------------------------------------
# 4. Runtime Secret Scrubber & Random-Nonce Content Fencing
# ---------------------------------------------------------------------------

_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----"), "[REDACTED:PRIVATE_KEY]"),
    (re.compile(r"(?<![A-Za-z0-9])AIza[0-9A-Za-z_-]{25,}"), "[REDACTED:GOOGLE_API_KEY]"),
    (re.compile(r"(?<![A-Za-z0-9])sk-(?:proj-|ant-|live-|test-)?[0-9A-Za-z_-]{18,}"), "[REDACTED:API_KEY]"),
    (re.compile(r"(?<![A-Za-z0-9])(?:gh[pousr]_[0-9A-Za-z]{20,}|github_pat_[0-9A-Za-z_]{20,})"), "[REDACTED:GITHUB_TOKEN]"),
    (re.compile(r"(?<![A-Za-z0-9])glpat-[0-9A-Za-z_-]{16,}"), "[REDACTED:GITLAB_TOKEN]"),
    (re.compile(r"\b(Bearer\s+)[A-Za-z0-9._~+/=-]{16,}", re.IGNORECASE), r"\1[REDACTED:BEARER]"),
)


def scrub_secrets(text: str, extra_secrets: list[str] | None = None) -> str:
    """Scrub API keys, tokens, PEM private keys, and active stored secrets from outputs & errors."""
    out = str(text or "")
    if not out:
        return out
    for pat, repl in _SECRET_PATTERNS:
        out = pat.sub(repl, out)

    # Exact-match redaction of stored secrets & GEMINI_API_KEY env var
    exact_vals: list[str] = list(extra_secrets or [])
    for env_k in ("GEMINI_API_KEY", "GOOGLE_API_KEY"):
        v = str(os.environ.get(env_k) or "").strip()
        if len(v) >= 12:
            exact_vals.append(v)
    try:
        for krec in list_api_keys():
            kv = str(krec.get("key") or "").strip()
            if len(kv) >= 12:
                exact_vals.append(kv)
    except Exception:
        pass

    for secret_val in set(exact_vals):
        if secret_val in out:
            out = out.replace(secret_val, "[REDACTED:STORED_SECRET]")
    return out


def fence_untrusted(source: str, content: str) -> str:
    """Wrap external/SSH/file data in a fresh random-nonce boundary (non-predictable by hostile output)."""
    nonce = secrets.token_hex(8)
    safe_body = str(content or "").replace(nonce, "[nonce]")
    safe_src = re.sub(r"[^a-zA-Z0-9_.:/-]+", "_", str(source or "external"))[:60]
    return (
        f"<<<NC_UNTRUSTED_{nonce} source={safe_src}>>>\n"
        f"{safe_body}\n"
        f"<<</NC_UNTRUSTED_{nonce}>>>"
    )


# ---------------------------------------------------------------------------
# 5. Outcome-Aware & Ping-Pong LoopGuard (Actually Wired into Worker!)
# ---------------------------------------------------------------------------

class LoopGuard:
    """Detects repeated identical tool calls, identical repeated outcomes, and A-B / A-B-C ping-pong loops."""

    def __init__(self, warn_threshold: int = 3, block_threshold: int = 5, outcome_block: int = 3, global_cap: int = 24) -> None:
        self.warn_threshold = warn_threshold
        self.block_threshold = block_threshold
        self.outcome_block = outcome_block
        self.global_cap = global_cap
        self._call_counts: dict[str, int] = {}
        self._outcome_counts: dict[str, int] = {}
        self._history: collections.deque[str] = collections.deque(maxlen=24)
        self._total = 0

    @staticmethod
    def _call_sig(tool_name: str, target: str, cmd: str) -> str:
        raw = f"{tool_name}|{target}|{' '.join(str(cmd or '').split())}"
        return hashlib.sha256(raw.encode("utf-8", errors="ignore")).hexdigest()[:16]

    def check_before(self, tool_name: str, target: str, cmd: str) -> tuple[str, str]:
        """Returns `(verdict, note)` where verdict is `'ok' | 'warn' | 'block'`."""
        self._total += 1
        if self._total > self.global_cap:
            return "block", f"LoopGuard: global tool-call cap ({self.global_cap}) reached for this turn."

        sig = self._call_sig(tool_name, target, cmd)
        self._call_counts[sig] = self._call_counts.get(sig, 0) + 1
        self._history.append(sig)

        mult = 3 if is_poll_command(cmd) else 1
        cnt = self._call_counts[sig]
        if cnt >= self.block_threshold * mult:
            return "block", f"LoopGuard: blocked after {cnt} repeated identical calls to `{cmd[:60]}`."

        # Ping-pong cycle detection: A-B-A-B-A-B (len 6) or A-B-C-A-B-C-A-B-C (len 9)
        h = list(self._history)
        if len(h) >= 6 and h[-2:] == h[-4:-2] == h[-6:-4] and h[-1] != h[-2]:
            return "block", "LoopGuard: detected repeating A-B-A-B-A-B ping-pong tool cycle."
        if len(h) >= 9 and h[-3:] == h[-6:-3] == h[-9:-6] and len(set(h[-3:])) > 1:
            return "block", "LoopGuard: detected repeating A-B-C-A-B-C ping-pong tool cycle."

        if cnt >= self.warn_threshold * mult:
            return "warn", f"LoopGuard notice: you ran this exact command {cnt} times; try a different approach or summarize."
        return "ok", ""

    def record_outcome(self, tool_name: str, target: str, cmd: str, output: str) -> tuple[str, str]:
        """Hash `(tool, target, cmd, output[:1000])`; block further repeats once same outcome repeats `outcome_block` times."""
        raw = f"{tool_name}|{target}|{' '.join(str(cmd or '').split())}|{str(output or '')[:1000]}"
        osig = hashlib.sha256(raw.encode("utf-8", errors="ignore")).hexdigest()[:16]
        self._outcome_counts[osig] = self._outcome_counts.get(osig, 0) + 1
        cnt = self._outcome_counts[osig]
        if cnt >= self.outcome_block:
            return "block", f"LoopGuard: identical output repeated {cnt} times for `{cmd[:60]}`; aborting futile retry."
        return "ok", ""


# ---------------------------------------------------------------------------
# 6. Tamper-Evident SHA-256 Audit Chain & Saved Prefix Permissions (SQLite WAL)
# ---------------------------------------------------------------------------

_DB_LOCK = threading.RLock()
_GENESIS_HASH = "0" * 64


def _open_security_db(db_path: Path | None = None) -> sqlite3.Connection:
    p = db_path or AI_DB_PATH
    p.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(p), timeout=30.0, isolation_level=None)
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA busy_timeout=30000;")
    conn.execute("PRAGMA foreign_keys=ON;")
    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS audit_entries (
                seq INTEGER PRIMARY KEY AUTOINCREMENT,
                ts REAL NOT NULL,
                target TEXT NOT NULL,
                action TEXT NOT NULL,
                detail TEXT NOT NULL,
                outcome TEXT NOT NULL,
                prev_hash TEXT NOT NULL,
                entry_hash TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS saved_permissions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                target TEXT NOT NULL,
                pattern TEXT NOT NULL,
                created_ts REAL NOT NULL,
                UNIQUE(target, pattern)
            )
            """
        )
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    try:
        os.chmod(p, 0o600)
    except OSError:
        pass
    return conn


def _compute_audit_hash(seq: int, ts_str: str, target: str, action: str, detail: str, outcome: str, prev_hash: str) -> str:
    payload = f"{seq}|{ts_str}|{target}|{action}|{detail}|{outcome}|{prev_hash}"
    return hashlib.sha256(payload.encode("utf-8", errors="replace")).hexdigest()


def record_audit_event(
    target: str,
    action: str,
    detail: str,
    outcome: str,
    *,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Append one tamper-evident hash-chained row into `audit_entries`."""
    safe_detail = scrub_secrets(str(detail or ""))[:400]
    ts = round(time.time(), 3)
    ts_str = f"{ts:.3f}"
    with _DB_LOCK:
        conn = _open_security_db(db_path)
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT seq, entry_hash FROM audit_entries ORDER BY seq DESC LIMIT 1").fetchone()
            next_seq = (int(row[0]) + 1) if row else 1
            prev_h = str(row[1]) if row else _GENESIS_HASH
            entry_h = _compute_audit_hash(next_seq, ts_str, target, action, safe_detail, outcome, prev_h)
            conn.execute(
                "INSERT INTO audit_entries(seq, ts, target, action, detail, outcome, prev_hash, entry_hash) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (next_seq, ts, target, action, safe_detail, outcome, prev_h, entry_h),
            )
            conn.execute("COMMIT")
            return {"seq": next_seq, "ts": ts, "target": target, "action": action, "outcome": outcome, "hash": entry_h}
        except Exception:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()


def verify_audit_chain(db_path: Path | None = None) -> tuple[bool, int, int]:
    """Recompute every SHA-256 link in `audit_entries`. Returns `(valid, total_rows, first_broken_seq)`."""
    with _DB_LOCK:
        conn = _open_security_db(db_path)
        try:
            rows = conn.execute(
                "SELECT seq, ts, target, action, detail, outcome, prev_hash, entry_hash FROM audit_entries ORDER BY seq ASC"
            ).fetchall()
        finally:
            conn.close()
    prev_h = _GENESIS_HASH
    for seq, ts, target, action, detail, outcome, stored_prev, stored_hash in rows:
        expected = _compute_audit_hash(int(seq), f"{float(ts):.3f}", str(target), str(action), str(detail), str(outcome), prev_h)
        if stored_prev != prev_h or stored_hash != expected:
            return False, len(rows), int(seq)
        prev_h = str(stored_hash)
    return True, len(rows), 0


def list_recent_audit(limit: int = 20, db_path: Path | None = None) -> list[dict[str, Any]]:
    with _DB_LOCK:
        conn = _open_security_db(db_path)
        try:
            rows = conn.execute(
                "SELECT seq, ts, target, action, detail, outcome, entry_hash FROM audit_entries ORDER BY seq DESC LIMIT ?",
                (max(1, int(limit)),),
            ).fetchall()
        finally:
            conn.close()
    return [
        {"seq": r[0], "ts": r[1], "target": r[2], "action": r[3], "detail": r[4], "outcome": r[5], "hash": r[6][:12]}
        for r in rows
    ]


def list_saved_permissions(target: str = "", db_path: Path | None = None) -> list[dict[str, Any]]:
    with _DB_LOCK:
        conn = _open_security_db(db_path)
        try:
            if target:
                rows = conn.execute(
                    "SELECT id, target, pattern, created_ts FROM saved_permissions WHERE target = ? ORDER BY pattern ASC",
                    (target,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT id, target, pattern, created_ts FROM saved_permissions ORDER BY target ASC, pattern ASC"
                ).fetchall()
        finally:
            conn.close()
    return [{"id": r[0], "target": r[1], "pattern": r[2], "created_ts": r[3]} for r in rows]


def save_permission_prefix(target: str, pattern: str, db_path: Path | None = None) -> bool:
    pat = str(pattern or "").strip()
    if not pat or pat in ("*", "* *"):
        return False
    with _DB_LOCK:
        conn = _open_security_db(db_path)
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "INSERT OR IGNORE INTO saved_permissions(target, pattern, created_ts) VALUES (?, ?, ?)",
                (str(target), pat, time.time()),
            )
            conn.execute("COMMIT")
        finally:
            conn.close()
    record_audit_event(target, "permission_save", pat, "saved", db_path=db_path)
    return True


def remove_saved_permission(rule_id: int, db_path: Path | None = None) -> bool:
    with _DB_LOCK:
        conn = _open_security_db(db_path)
        try:
            conn.execute("BEGIN IMMEDIATE")
            cur = conn.execute("DELETE FROM saved_permissions WHERE id = ?", (int(rule_id),))
            conn.execute("COMMIT")
            ok = cur.rowcount > 0
        finally:
            conn.close()
    if ok:
        record_audit_event("system", "permission_remove", f"id={rule_id}", "removed", db_path=db_path)
    return ok


def clear_saved_permissions(db_path: Path | None = None) -> int:
    with _DB_LOCK:
        conn = _open_security_db(db_path)
        try:
            conn.execute("BEGIN IMMEDIATE")
            cur = conn.execute("DELETE FROM saved_permissions")
            conn.execute("COMMIT")
            cnt = cur.rowcount
        finally:
            conn.close()
    record_audit_event("system", "permission_clear", f"cleared={cnt}", "cleared", db_path=db_path)
    return cnt

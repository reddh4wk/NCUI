#!/usr/bin/env python3
"""4-Layer Hardened Multi-Lane Tmux Execution Broker (`tmux -S ncui-ai` + bwrap + systemd cgroup v2).

Single Chokepoint Guarantee:
  - No AI tool ever executes via direct `subprocess.Popen(cmd, shell=True)` or hidden SSH pipes.
  - Every local and SSH command runs visibly inside an isolated tmux lane on `$XDG_RUNTIME_DIR/ncui-ai/tmux.sock`.
  - When `bwrap` userns is active, each lane runs with a private `/dev/pts` (host terminals do not exist),
    unmounted host tmux/Wayland/Niri sockets, and `--ro-bind / /` kernel EROFS enforcement in `ro_auto` mode.
  - Each lane lives in a dedicated `systemd --user` cgroup v2 scope (`ncui-ai.slice`), preventing background escape.
"""

from __future__ import annotations

import collections
import json
import os
import re
import secrets
import shlex
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable

from core.ai_config import AI_TMUX_SOCK, RUNTIME_DIR, discover_ssh_hosts, ensure_runtime_dir, load_ai_cfg
from core.ai_security import assess_command_risk, fence_untrusted, is_readonly_scanned, scrub_secrets

TMUX_CONF_PATH = RUNTIME_DIR / "tmux.conf"
LANES_DIR = RUNTIME_DIR / "lanes"
OUTPUTS_DIR = RUNTIME_DIR / "outputs"
LANES_META_PATH = RUNTIME_DIR / "lanes.json"
CGROUP_SLICE = "ncui-ai.slice"

_SPILL_MAX_BYTES = 51_200
_SPILL_MAX_LINES = 2_000
_SPILL_HEAD_LINES = 25
_SPILL_TAIL_LINES = 25
_SPILL_PREVIEW_BYTES = 10_240
_SPILL_KEEP_FILES = 32
_SPILL_MAX_AGE_S = 7 * 86400

_CAP_CACHE: dict[str, bool] = {}


def _ensure_outputs_dir() -> Path:
    ensure_runtime_dir()
    OUTPUTS_DIR.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(OUTPUTS_DIR, 0o700)
    except OSError:
        pass
    return OUTPUTS_DIR


def _prune_spill_outputs() -> None:
    if not OUTPUTS_DIR.is_dir():
        return
    now = time.time()
    files: list[tuple[float, Path]] = []
    for f in OUTPUTS_DIR.glob("tool_*.log"):
        try:
            mt = f.stat().st_mtime
            if (now - mt) > _SPILL_MAX_AGE_S:
                f.unlink(missing_ok=True)
            else:
                files.append((mt, f))
        except OSError:
            continue
    files.sort(key=lambda x: x[0], reverse=True)
    for _, old_f in files[_SPILL_KEEP_FILES:]:
        try:
            old_f.unlink(missing_ok=True)
        except OSError:
            pass


def _utf8_cap(text: str, max_bytes: int) -> str:
    raw = text.encode("utf-8", errors="replace")
    if len(raw) <= max_bytes:
        return text
    return raw[:max_bytes].decode("utf-8", errors="ignore")


def _spill_and_preview_output(
    out_file: Path,
    *,
    spill_on_overflow: bool = True,
    max_bytes: int = _SPILL_MAX_BYTES,
    max_lines: int = _SPILL_MAX_LINES,
    preview_bytes: int = _SPILL_PREVIEW_BYTES,
) -> tuple[str, str]:
    """O(1)-RAM output reader with UTF-8-safe head+tail preview & 0600 spill-to-disk for large logs.

    Returns `(scrubbed_output_for_model, spill_path_or_empty)`.
    """
    if not out_file.is_file():
        return "(no output)", ""
    try:
        size = out_file.stat().st_size
    except OSError:
        return "(no output)", ""
    if size == 0:
        return "(no output)", ""

    # Fast path: small file within byte cap — count lines in streaming fashion (bounded RAM)
    head: list[str] = []
    tail: collections.deque[str] = collections.deque(maxlen=_SPILL_TAIL_LINES)
    total_lines = 0
    small_buf: list[str] = []
    within_small = size <= max_bytes

    try:
        with out_file.open("rb") as fh:
            for raw_ln in fh:
                total_lines += 1
                ln = raw_ln.decode("utf-8", errors="replace").rstrip("\r\n")
                if len(head) < _SPILL_HEAD_LINES:
                    head.append(ln)
                tail.append(ln)
                if within_small:
                    if total_lines <= max_lines:
                        small_buf.append(ln)
                    else:
                        within_small = False
                        small_buf.clear()
    except OSError as exc:
        return f"(failed reading output: {exc})", ""

    if within_small and total_lines <= max_lines:
        return scrub_secrets("\n".join(small_buf)).strip() or "(no output)", ""

    # Large output -> spill raw file to 0600 rotating outputs dir & build bounded UTF-8-safe head+tail preview
    spill_path = ""
    if spill_on_overflow:
        odir = _ensure_outputs_dir()
        dst = odir / f"tool_{int(time.time())}_{secrets.token_hex(4)}.log"
        try:
            shutil.copy2(out_file, dst)
            os.chmod(dst, 0o600)
            spill_path = str(dst)
            _prune_spill_outputs()
        except OSError:
            spill_path = ""

    head_txt = _utf8_cap("\n".join(head), preview_bytes // 2)
    tail_txt = _utf8_cap("\n".join(tail), preview_bytes // 2)
    omitted = max(0, total_lines - len(head) - len(tail))
    size_kb = size / 1024.0
    note = (
        f"[... {omitted} lines omitted; full output ({total_lines} lines, {size_kb:.1f} KiB) "
        f"saved to {spill_path} — inspect with grep/sed/tail ...]"
        if spill_path
        else f"[... {omitted} lines omitted ({total_lines} lines, {size_kb:.1f} KiB) ...]"
    )
    combined = f"{head_txt}\n{note}\n{tail_txt}"
    return scrub_secrets(combined).strip() or "(no output)", spill_path


def probe_isolation_caps() -> dict[str, bool]:
    """Empirically check tmux, bwrap userns, and systemd --user scope availability on this kernel."""
    if _CAP_CACHE:
        return dict(_CAP_CACHE)
    has_tmux = bool(shutil.which("tmux"))
    has_bwrap = False
    if shutil.which("bwrap"):
        try:
            r = subprocess.run(
                ["bwrap", "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc", "--", "/bin/true"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=3.0,
            )
            has_bwrap = (r.returncode == 0)
        except Exception:
            has_bwrap = False
    has_cgroup = False
    if shutil.which("systemd-run"):
        try:
            r = subprocess.run(
                ["systemd-run", "--user", "--scope", "--quiet", "/bin/true"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=3.0,
            )
            has_cgroup = (r.returncode == 0)
        except Exception:
            has_cgroup = False
    _CAP_CACHE.update({"tmux": has_tmux, "bwrap": has_bwrap, "cgroup": has_cgroup})
    return dict(_CAP_CACHE)


def validate_command(command: str) -> tuple[bool, str, bool]:
    """Inspect command via fail-closed POSIX scanner & threat/egress rules.

    Returns `(allowed, reason, requires_force_confirm)`.
    """
    allowed, reason, force_confirm, _tags, _scan = assess_command_risk(command)
    return allowed, reason, force_confirm


def is_readonly_command(command: str) -> bool:
    """Return True strictly when every extracted subcommand is provably read-only inspection."""
    return is_readonly_scanned(command)


def _ensure_tmux_conf() -> Path:
    ensure_runtime_dir()
    LANES_DIR.mkdir(parents=True, exist_ok=True)
    conf_text = (
        "set -g status off\n"
        "set -g mouse off\n"
        "set -g history-limit 20000\n"
        "set -g remain-on-exit on\n"
        "set -g default-terminal \"xterm-256color\"\n"
        "set -ga terminal-overrides \",*:Tc\"\n"
        "set -g allow-passthrough off\n"
        "set -g focus-events off\n"
    )
    if not TMUX_CONF_PATH.is_file() or TMUX_CONF_PATH.read_text(encoding="utf-8") != conf_text:
        TMUX_CONF_PATH.write_text(conf_text, encoding="utf-8")
    return TMUX_CONF_PATH


def _tmux_cmd(*args: str, timeout: float = 8.0) -> tuple[bool, str]:
    _ensure_tmux_conf()
    env = dict(os.environ)
    env.pop("TMUX", None)
    env.pop("TMUX_PANE", None)
    try:
        r = subprocess.run(
            ["tmux", "-S", str(AI_TMUX_SOCK), "-f", str(TMUX_CONF_PATH), *args],
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        return r.returncode == 0, (r.stdout or r.stderr or "").strip()
    except Exception as exc:
        return False, str(exc)


def _lane_cgroup_pids(unit_name: str) -> int:
    if not unit_name:
        return 0
    uid = os.getuid()
    cg_paths = [
        Path(f"/sys/fs/cgroup/user.slice/user-{uid}.slice/user@{uid}.service/ncui.slice/{CGROUP_SLICE}/{unit_name}.scope/cgroup.procs"),
        Path(f"/sys/fs/cgroup/user.slice/user-{uid}.slice/user@{uid}.service/{CGROUP_SLICE}/{unit_name}.scope/cgroup.procs"),
        Path(f"/sys/fs/cgroup/user.slice/user-{uid}.slice/user@{uid}.service/app.slice/{unit_name}.scope/cgroup.procs"),
    ]
    for cp in cg_paths:
        if cp.is_file():
            try:
                return len([ln for ln in cp.read_text().splitlines() if ln.strip()])
            except OSError:
                pass
    return 0


class TmuxLaneBroker:
    """Thread-safe manager for isolated multi-lane AI tmux sessions."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._lanes: dict[str, dict[str, Any]] = {}
        self._load_meta()

    def _load_meta(self) -> None:
        if LANES_META_PATH.is_file():
            try:
                data = json.loads(LANES_META_PATH.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    self._lanes = data
            except Exception:
                self._lanes = {}
        self.prune_dead_lanes()

    def _save_meta(self) -> None:
        ensure_runtime_dir()
        try:
            LANES_META_PATH.write_text(json.dumps(self._lanes, indent=2), encoding="utf-8")
            os.chmod(LANES_META_PATH, 0o600)
        except OSError:
            pass

    def _live_tmux_sessions(self) -> set[str]:
        ok, out = _tmux_cmd("list-sessions", "-F", "#{session_name}")
        if not ok or not out:
            return set()
        return {ln.strip() for ln in out.splitlines() if ln.strip()}

    def prune_dead_lanes(self) -> None:
        live = self._live_tmux_sessions()
        with self._lock:
            dead = [lid for lid in self._lanes if lid not in live]
            for lid in dead:
                self._lanes.pop(lid, None)
            # Re-register any orphaned tmux sessions on our private socket
            for s in sorted(live):
                if s.startswith("ai_lane_") and s not in self._lanes:
                    self._lanes[s] = {
                        "id": s,
                        "target": "local",
                        "readonly": False,
                        "busy": False,
                        "last_cmd": "",
                        "unit": "",
                        "created_ts": time.time(),
                        "sandbox": "unknown",
                    }
            self._save_meta()

    def list_lanes(self) -> list[dict[str, Any]]:
        self.prune_dead_lanes()
        with self._lock:
            out: list[dict[str, Any]] = []
            for lid in sorted(self._lanes.keys()):
                info = dict(self._lanes[lid])
                info["pids"] = _lane_cgroup_pids(str(info.get("unit") or ""))
                out.append(info)
            return out

    def _build_lane_shell_argv(
        self,
        lane_id: str,
        target: str,
        readonly: bool,
        unit_name: str,
        cfg: dict[str, Any],
    ) -> tuple[list[str], str]:
        caps = probe_isolation_caps()
        perms = cfg.get("permissions", {})
        want_bwrap = bool(perms.get("use_bwrap", True)) and caps["bwrap"]
        want_cgroup = bool(perms.get("use_cgroup", True)) and caps["cgroup"]
        allow_disp = bool(perms.get("allow_display_in_lanes", False))

        lane_dir = LANES_DIR / lane_id
        lane_dir.mkdir(parents=True, exist_ok=True)
        os.chmod(lane_dir, 0o700)

        uid = os.getuid()
        runtime_root = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{uid}"
        home_dir = str(Path.home())
        is_ssh = target.startswith("ssh:")

        inner_shell = [
            "/bin/bash",
            "--noprofile",
            "--norc",
            "-c",
            (
                f"export PS1='\\[\\033[1;36m\\][{lane_id}:{target}]\\[\\033[0m\\] $ '; "
                "export TERM=xterm-256color; "
                "unset TMUX TMUX_PANE WAYLAND_DISPLAY DISPLAY NIRI_SOCKET SWAYSOCK HYPRLAND_INSTANCE_SIGNATURE; "
                "exec /bin/bash --noprofile --norc"
            ),
        ]

        if want_bwrap:
            bw: list[str] = ["bwrap", "--die-with-parent"]
            if readonly and not is_ssh:
                bw.extend(["--ro-bind", "/", "/"])
            else:
                bw.extend(["--bind", "/", "/"])
            # Private /dev with empty isolated /dev/pts -> host terminals cannot exist inside lane
            bw.extend(["--dev", "/dev", "--proc", "/proc"])
            # Hide host /tmp/tmux-$UID and host Wayland/Niri/tmux sockets in XDG_RUNTIME_DIR
            tmux_tmp = f"/tmp/tmux-{uid}"
            bw.extend(["--dir", tmux_tmp, "--tmpfs", tmux_tmp])
            if not allow_disp:
                bw.extend(["--tmpfs", runtime_root])
            # Re-expose ONLY this lane's private IPC folder, spilled outputs RO dir, and ssh-agent (SSH lanes only)
            out_dir = _ensure_outputs_dir()
            bw.extend(["--dir", str(lane_dir), "--bind", str(lane_dir), str(lane_dir)])
            bw.extend(["--dir", str(out_dir), "--ro-bind", str(out_dir), str(out_dir)])
            ssh_sock = os.environ.get("SSH_AUTH_SOCK", "")
            if is_ssh and ssh_sock and os.path.exists(ssh_sock):
                bw.extend(["--ro-bind", ssh_sock, ssh_sock])
            if os.path.isdir("/run/dbus"):
                bw.extend(["--ro-bind", "/run/dbus", "/run/dbus"])
            if os.path.isdir("/run/systemd"):
                bw.extend(["--ro-bind", "/run/systemd", "/run/systemd"])

            bw.extend([
                "--clearenv",
                "--setenv", "HOME", home_dir,
                "--setenv", "USER", os.environ.get("USER", ""),
                "--setenv", "PATH", "/usr/local/bin:/usr/bin:/bin",
                "--setenv", "LANG", os.environ.get("LANG", "C.UTF-8"),
                "--setenv", "TERM", "xterm-256color",
                "--setenv", "NC_AI_LANE", lane_id,
                "--setenv", "NC_AI_TARGET", target,
            ])
            if is_ssh and ssh_sock and os.path.exists(ssh_sock):
                bw.extend(["--setenv", "SSH_AUTH_SOCK", ssh_sock])
            if allow_disp:
                for k in ("WAYLAND_DISPLAY", "DISPLAY", "NIRI_SOCKET", "XDG_RUNTIME_DIR"):
                    if os.environ.get(k):
                        bw.extend(["--setenv", k, os.environ[k]])
            bw.append("--")
            bw.extend(inner_shell)
            cmd_argv = bw
            sandbox_tag = "bwrap-ro+devpts" if (readonly and not is_ssh) else "bwrap+devpts"
        else:
            cmd_argv = inner_shell
            sandbox_tag = "env-sanitized"

        if want_cgroup:
            cmd_argv = [
                "systemd-run",
                "--user",
                "--scope",
                "--quiet",
                f"--slice={CGROUP_SLICE}",
                f"--unit={unit_name}",
                f"--description=NC-UI AI Observable Tmux Lane ({lane_id})",
                "--",
                *cmd_argv,
            ]
            sandbox_tag += "+cgroup"
        return cmd_argv, sandbox_tag

    def _spawn_lane(self, target: str, readonly: bool, cfg: dict[str, Any]) -> str:
        with self._lock:
            existing_nums = []
            for lid in self._lanes:
                m = re.match(r"^ai_lane_(\d+)$", lid)
                if m:
                    existing_nums.append(int(m.group(1)))
            next_n = 1
            while next_n in existing_nums:
                next_n += 1
            lane_id = f"ai_lane_{next_n}"
            unit_name = f"ncui-ai-lane-{next_n}-{secrets.token_hex(2)}"
            # Reserve immediately so concurrent callers allocate distinct lanes
            self._lanes[lane_id] = {
                "id": lane_id,
                "target": target,
                "readonly": bool(readonly),
                "busy": True,
                "last_cmd": "",
                "unit": unit_name,
                "created_ts": time.time(),
                "sandbox": "starting",
            }
            self._save_meta()

        argv, sandbox_tag = self._build_lane_shell_argv(lane_id, target, readonly, unit_name, cfg)
        shell_cmd_str = " ".join(shlex.quote(a) for a in argv)
        ok, err = _tmux_cmd("new-session", "-d", "-s", lane_id, "-x", "120", "-y", "34", shell_cmd_str)
        if not ok:
            with self._lock:
                self._lanes.pop(lane_id, None)
                self._save_meta()
            raise RuntimeError(f"Failed to start tmux lane '{lane_id}': {err}")

        with self._lock:
            if lane_id in self._lanes:
                self._lanes[lane_id]["sandbox"] = sandbox_tag
                self._save_meta()

        # Brief wait for bash prompt readiness inside bwrap
        time.sleep(0.18)
        return lane_id

    def acquire_lane(self, target: str, readonly: bool, cfg: dict[str, Any]) -> str:
        """Reuse an idle lane matching (target, readonly), or allocate a parallel lane up to max_parallel_lanes."""
        self.prune_dead_lanes()
        max_lanes = int(cfg.get("permissions", {}).get("max_parallel_lanes", 4))
        with self._lock:
            for lid, info in sorted(self._lanes.items()):
                if not info.get("busy") and info.get("target") == target and bool(info.get("readonly")) == bool(readonly):
                    info["busy"] = True
                    self._save_meta()
                    return lid
            if len(self._lanes) >= max_lanes:
                # Reclaim oldest idle lane if at capacity
                idle = [v for v in self._lanes.values() if not v.get("busy")]
                if idle:
                    idle.sort(key=lambda x: x.get("created_ts", 0))
                    victim = idle[0]["id"]
                    self._lock.release()
                    try:
                        self.kill_lane(victim)
                    finally:
                        self._lock.acquire()
                else:
                    raise RuntimeError(f"All {max_lanes} parallel AI tmux lanes are busy")
        return self._spawn_lane(target, readonly, cfg)

    def release_lane(self, lane_id: str) -> None:
        with self._lock:
            if lane_id in self._lanes:
                self._lanes[lane_id]["busy"] = False
                self._save_meta()

    def _watch_bg_lane(
        self,
        lane_id: str,
        target: str,
        command: str,
        script_file: Path,
        done_file: Path,
        out_file: Path,
        on_bg_done: Callable[[dict[str, Any]], None] | None,
    ) -> None:
        """Lightweight daemon watcher for auto-backgrounded tmux lanes."""
        deadline = time.monotonic() + 3600.0
        rc = 1
        try:
            while time.monotonic() < deadline:
                if done_file.is_file():
                    try:
                        rc = int(done_file.read_text(encoding="utf-8").strip())
                    except Exception:
                        rc = 1
                    break
                if lane_id not in self._live_tmux_sessions():
                    rc = 137
                    break
                time.sleep(0.5)
            preview, spill_path = _spill_and_preview_output(out_file)
            if target.startswith("ssh:"):
                preview = fence_untrusted(target, preview)
            res = {
                "ok": rc == 0,
                "exit_code": rc,
                "lane": lane_id,
                "target": target,
                "command": command,
                "backgrounded": True,
                "spill_path": spill_path,
                "output": preview,
            }
            if on_bg_done is not None:
                try:
                    on_bg_done(res)
                except Exception:
                    pass
        finally:
            for tmp_p in (script_file, done_file, out_file):
                try:
                    tmp_p.unlink(missing_ok=True)
                except OSError:
                    pass
            with self._lock:
                if lane_id in self._lanes:
                    self._lanes[lane_id]["backgrounded"] = False
            self.release_lane(lane_id)

    def run_command(
        self,
        target: str,
        command: str,
        *,
        readonly: bool = False,
        timeout_s: float = 120.0,
        idle_timeout_s: float = 45.0,
        auto_bg: bool = False,
        on_bg_done: Callable[[dict[str, Any]], None] | None = None,
        cancel_ev: threading.Event | None = None,
        cfg: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Execute `command` strictly inside an isolated visible tmux lane with spill-to-disk, dual timeout & optional auto-bg."""
        c = cfg if cfg is not None else load_ai_cfg()
        ok_v, reason, _ = validate_command(command)
        if not ok_v:
            return {"ok": False, "exit_code": 126, "lane": "", "target": target, "output": reason}

        lane_id = self.acquire_lane(target, readonly, c)
        lane_dir = LANES_DIR / lane_id
        lane_dir.mkdir(parents=True, exist_ok=True)
        tok = secrets.token_hex(6)
        out_file = lane_dir / f"out_{tok}.log"
        done_file = lane_dir / f"done_{tok}.rc"
        script_file = lane_dir / f"run_{tok}.sh"

        with self._lock:
            if lane_id in self._lanes:
                self._lanes[lane_id]["last_cmd"] = command[:160]
                self._lanes[lane_id]["backgrounded"] = False
                self._save_meta()

        # Build the exact visible execution wrapper inside the lane
        ts = time.strftime("%H:%M:%S")
        banner_cmd = command.replace("'", "'\\''")
        if target.startswith("ssh:"):
            alias = target[4:]
            hosts = {h["alias"]: h for h in discover_ssh_hosts(c)}
            hinfo = hosts.get(alias)
            if not hinfo:
                self.release_lane(lane_id)
                return {"ok": False, "exit_code": 2, "lane": lane_id, "target": target, "output": f"Unknown SSH host '{alias}'"}
            ssh_args = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10"]
            if hinfo.get("custom"):
                if hinfo.get("port") and int(hinfo["port"]) != 22:
                    ssh_args.extend(["-p", str(hinfo["port"])])
                dest = f"{hinfo['user']}@{hinfo['hostname']}" if hinfo.get("user") else str(hinfo["hostname"])
                ssh_args.append(dest)
            else:
                ssh_args.append(alias)
            ssh_args.append("--")
            ssh_args.append(command)
            exec_line = " ".join(shlex.quote(a) for a in ssh_args)
        else:
            exec_line = f"/bin/bash --noprofile --norc -c {shlex.quote(command)}"

        wrapper = (
            "#!/bin/bash\n"
            f"printf '\\n\\033[1;36m── [{ts}] {target} $ %s ──\\033[0m\\n' '{banner_cmd}'\n"
            f"({exec_line}) 2>&1 | tee {shlex.quote(str(out_file))}\n"
            "__nc_rc=${PIPESTATUS[0]}\n"
            f"printf '\\033[2m── exit=%s ──\\033[0m\\n' \"$__nc_rc\"\n"
            f"printf '%s\\n' \"$__nc_rc\" > {shlex.quote(str(done_file))}.tmp && mv -f {shlex.quote(str(done_file))}.tmp {shlex.quote(str(done_file))}\n"
        )
        script_file.write_text(wrapper, encoding="utf-8")
        os.chmod(script_file, 0o700)

        handed_to_bg = False
        try:
            ok_s, err_s = _tmux_cmd("send-keys", "-t", lane_id, f"bash {shlex.quote(str(script_file))}", "C-m")
            if not ok_s:
                return {"ok": False, "exit_code": 1, "lane": lane_id, "target": target, "output": f"tmux send-keys failed: {err_s}"}

            now_m = time.monotonic()
            deadline = now_m + max(0.3, float(timeout_s))
            last_activity = now_m
            last_size = -1

            while True:
                if cancel_ev is not None and cancel_ev.is_set():
                    _tmux_cmd("send-keys", "-t", lane_id, "C-c")
                    return {"ok": False, "exit_code": 130, "lane": lane_id, "target": target, "output": "Interrupted by user"}
                if done_file.is_file():
                    break
                cur_m = time.monotonic()
                if out_file.is_file():
                    try:
                        sz = out_file.stat().st_size
                        if sz != last_size:
                            last_size = sz
                            last_activity = cur_m
                    except OSError:
                        pass

                # 1. Idle no-output stall timeout (unless command is still actively producing output)
                if idle_timeout_s > 0 and (cur_m - last_activity) >= idle_timeout_s and cur_m < deadline:
                    _tmux_cmd("send-keys", "-t", lane_id, "C-c")
                    partial, spill_p = _spill_and_preview_output(out_file)
                    return {
                        "ok": False,
                        "exit_code": 124,
                        "idle_timeout": True,
                        "lane": lane_id,
                        "target": target,
                        "spill_path": spill_p,
                        "output": f"{partial}\n[Idle stall: no output for {idle_timeout_s:.1f}s; sent SIGINT]".strip(),
                    }

                # 2. Absolute timeout -> auto-background (keep lane alive!) or SIGINT
                if cur_m >= deadline:
                    partial, spill_p = _spill_and_preview_output(out_file, spill_on_overflow=False)
                    if auto_bg:
                        handed_to_bg = True
                        with self._lock:
                            if lane_id in self._lanes:
                                self._lanes[lane_id]["backgrounded"] = True
                                self._save_meta()
                        threading.Thread(
                            target=self._watch_bg_lane,
                            args=(lane_id, target, command, script_file, done_file, out_file, on_bg_done),
                            daemon=True,
                        ).start()
                        return {
                            "ok": True,
                            "exit_code": 0,
                            "backgrounded": True,
                            "lane": lane_id,
                            "target": target,
                            "spill_path": spill_p,
                            "output": (
                                f"{partial}\n[Command still running in observable tmux lane `{lane_id}` after "
                                f"{timeout_s:.1f}s. Do NOT poll in a loop; completion will notify automatically.]"
                            ).strip(),
                        }
                    _tmux_cmd("send-keys", "-t", lane_id, "C-c")
                    return {
                        "ok": False,
                        "exit_code": 124,
                        "lane": lane_id,
                        "target": target,
                        "spill_path": spill_p,
                        "output": f"{partial}\n[Timed out after {timeout_s:.1f}s; sent SIGINT]".strip(),
                    }
                time.sleep(0.08)

            try:
                rc = int(done_file.read_text(encoding="utf-8").strip())
            except Exception:
                rc = 1
            final_out, spill_path = _spill_and_preview_output(out_file)
            if target.startswith("ssh:"):
                final_out = fence_untrusted(target, final_out)
            return {
                "ok": rc == 0,
                "exit_code": rc,
                "lane": lane_id,
                "target": target,
                "spill_path": spill_path,
                "output": final_out,
            }
        finally:
            if not handed_to_bg:
                for tmp_p in (script_file, done_file, out_file):
                    try:
                        tmp_p.unlink(missing_ok=True)
                    except OSError:
                        pass
                self.release_lane(lane_id)

    def interrupt_lane(self, lane_id: str) -> bool:
        ok, _ = _tmux_cmd("send-keys", "-t", lane_id, "C-c")
        return ok

    def interrupt_all(self) -> int:
        cnt = 0
        for ln in self.list_lanes():
            if self.interrupt_lane(ln["id"]):
                cnt += 1
        return cnt

    def kill_lane(self, lane_id: str) -> bool:
        unit = ""
        with self._lock:
            info = self._lanes.pop(lane_id, None)
            if info:
                unit = str(info.get("unit") or "")
            self._save_meta()
        ok, _ = _tmux_cmd("kill-session", "-t", lane_id)
        if unit and shutil.which("systemctl"):
            try:
                subprocess.run(
                    ["systemctl", "--user", "stop", f"{unit}.scope"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=3.0,
                )
            except Exception:
                pass
        return ok

    def kill_all_lanes(self) -> int:
        lanes = self.list_lanes()
        for ln in lanes:
            self.kill_lane(ln["id"])
        _tmux_cmd("kill-server")
        if shutil.which("systemctl"):
            try:
                subprocess.run(
                    ["systemctl", "--user", "stop", CGROUP_SLICE],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=3.0,
                )
            except Exception:
                pass
        return len(lanes)

    def attach_argv(self, lane_id: str) -> list[str]:
        _ensure_tmux_conf()
        return ["tmux", "-S", str(AI_TMUX_SOCK), "attach-session", "-t", lane_id]


_BROKER: TmuxLaneBroker | None = None


def get_tmux_broker() -> TmuxLaneBroker:
    global _BROKER
    if _BROKER is None:
        _BROKER = TmuxLaneBroker()
    return _BROKER

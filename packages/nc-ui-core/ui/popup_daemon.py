#!/usr/bin/env python3
"""Pre-warmed resident GTK4 popup & Control Center daemon (`ui/popup_daemon.py`).

Listens on `$XDG_RUNTIME_DIR/nc-ui.sock` (mode `0600`) with newline-delimited JSON
matching the native Rust `nc-ctl` client (`rust/crates/nc-ctl/src/main.rs`).
Keeps `Gtk 4.0`, `Gtk4LayerShell 1.0`, `PangoCairo`, and `ui.shell` imported in RAM
so bar popup opens drop from ~250-450 ms cold Python starts to ~15-40 ms.
"""

from __future__ import annotations

import ctypes
import fcntl
import gc
import json
import os
import signal
import socket
import threading
from typing import Any

from ui.gtk4_helpers import init_gtk4_layer_shell

# Keep resident popup daemon lightweight (avoids mapping ~200 MB Vulkan/GL driver for text/Cairo cards).
os.environ.setdefault("GSK_RENDERER", "cairo")
init_gtk4_layer_shell()

import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, GLib, Gtk  # noqa: E402

from core import log  # noqa: E402
from core.config import reload_config_in_place, reload_theme_in_place  # noqa: E402
from core.i18n import get_active_language, reload_locale  # noqa: E402
from core.state import STATE  # noqa: E402
from ui.shell import ShellWindow  # noqa: E402

ACTIVE_POPUP_FILE = "/tmp/nc_ui_active_popup.json"


def _runtime_dir() -> str:
    return os.environ.get("XDG_RUNTIME_DIR", "").strip() or f"/run/user/{os.geteuid()}"


def ui_socket_path() -> str:
    return os.environ.get("NC_UI_SOCKET", "").strip() or os.path.join(_runtime_dir(), "nc-ui.sock")


def ui_lock_path() -> str:
    sp = ui_socket_path()
    return (sp[:-5] if sp.endswith(".sock") else sp) + ".lock"


def ui_popup_marker_path() -> str:
    return os.path.join(os.path.dirname(ui_socket_path()) or _runtime_dir(), "nc-ui-popup.open")


def _set_proc_name(name: str) -> None:
    try:
        libc = ctypes.CDLL("libc.so.6")
        libc.prctl(15, name.encode("utf-8")[:15] + b"\x00", 0, 0, 0)
    except Exception:
        pass


def send_daemon_ipc(payload: dict[str, Any], timeout: float = 0.6) -> dict[str, Any] | None:
    sock_p = ui_socket_path()
    if not os.path.exists(sock_p):
        return None
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(timeout)
            s.connect(sock_p)
            s.sendall((json.dumps(payload, separators=(",", ":")) + "\n").encode("utf-8"))
            chunks: list[bytes] = []
            while True:
                buf = s.recv(4096)
                if not buf:
                    break
                chunks.append(buf)
                if b"\n" in buf:
                    break
            raw = b"".join(chunks).decode("utf-8", errors="replace").splitlines()
            if raw:
                data = json.loads(raw[0].strip())
                return data if isinstance(data, dict) else None
    except OSError:
        return None
    except ValueError:
        return None
    return None


class PopupDaemon:
    def __init__(self, loop: GLib.MainLoop, sock_path: str) -> None:
        self.loop = loop
        self.sock_path = sock_path
        self.stop_evt = threading.Event()
        self._wins: list[ShellWindow] = []
        self._active_mode = ""
        self._active_target = ""
        self._closing = False
        self._srv_sock: socket.socket | None = None

    def _clear_stale_active_file(self) -> None:
        try:
            if os.path.exists(ACTIVE_POPUP_FILE):
                os.unlink(ACTIVE_POPUP_FILE)
        except OSError:
            pass

    def _set_popup_marker(self, panel_id: str) -> None:
        mp = ui_popup_marker_path()
        try:
            if panel_id:
                os.makedirs(os.path.dirname(mp), exist_ok=True)
                tmp = f"{mp}.tmp.{os.getpid()}"
                with open(tmp, "w", encoding="utf-8") as f:
                    f.write(panel_id)
                os.replace(tmp, mp)
            elif os.path.exists(mp):
                os.unlink(mp)
        except OSError:
            pass

    def _close_active(self) -> bool:
        if self._closing:
            return False
        wins = list(self._wins)
        if not wins:
            self._active_mode = ""
            self._active_target = ""
            self._set_popup_marker("")
            return False
        self._closing = True
        self._wins.clear()
        self._active_mode = ""
        self._active_target = ""
        self._set_popup_marker("")
        try:
            for w in wins:
                try:
                    w.set_visible(False)
                    w.destroy()
                except Exception as exc:
                    log.debug(f"popup_daemon destroy error: {exc}")
            self._clear_stale_active_file()
            gc.collect(0)
        finally:
            self._closing = False
        return True

    def _reload_runtime_state(self) -> None:
        try:
            cfg = reload_config_in_place()
            reload_theme_in_place()
            if hasattr(STATE, "reload"):
                STATE.reload()
            want_lang = str((cfg.get("general") or {}).get("language") or "").strip().lower()
            if want_lang in ("en", "it") and want_lang != get_active_language():
                reload_locale(want_lang)
        except Exception as exc:
            log.debug(f"popup_daemon reload warning: {exc}")

    def _handle_on_main(self, req: dict[str, Any]) -> dict[str, Any]:
        cmd = str(req.get("cmd") or "").strip()
        if cmd == "status":
            return {
                "ok": True,
                "pid": os.getpid(),
                "active": bool(self._wins),
                "mode": self._active_mode,
                "target": self._active_target,
            }
        if cmd == "close":
            closed = self._close_active()
            return {"ok": True, "closed": closed}
        if cmd == "bar-dismiss":
            for_panel = str(req.get("for_panel") or "").strip()
            try:
                delay_ms = max(40, min(1500, int(req.get("delay_ms") or 340)))
            except (TypeError, ValueError):
                delay_ms = 340
            force = bool(req.get("force", False))
            if self._wins and self._active_mode == "popup" and (not for_panel or for_panel == self._active_target):
                self._wins[0].schedule_external_dismiss(delay_ms, force=force)
            return {"ok": True}
        if cmd == "bar-stay":
            for_panel = str(req.get("for_panel") or "").strip()
            if self._wins and self._active_mode == "popup" and (not for_panel or for_panel == self._active_target):
                self._wins[0].cancel_external_dismiss()
            return {"ok": True}
        if cmd == "quit":
            self._close_active()
            self.stop_evt.set()
            GLib.idle_add(lambda: (self.loop.quit() if self.loop.is_running() else None, False)[1])
            return {"ok": True}
        if cmd != "toggle":
            return {"ok": False, "error": f"Unknown cmd: {cmd}"}

        mode = str(req.get("mode") or "popup").strip()
        target = str(req.get("target") or "").strip()
        subtab = str(req.get("subtab") or "").strip()
        anchor_x = req.get("anchor_x")
        if anchor_x is not None:
            try:
                anchor_x = int(anchor_x)
            except (TypeError, ValueError):
                anchor_x = None
        is_kbd = bool(req.get("kbd", False))
        is_search = bool(req.get("search", False))

        if self._wins:
            same = (
                mode == "settings"
                and self._active_mode == "settings"
                and not target
                and not subtab
                and not is_search
            ) or (
                self._active_mode == mode
                and self._active_target == target
                and not subtab
                and not is_search
            )
            if same:
                self._close_active()
                return {"ok": True, "action": "closed"}
            self._close_active()

        self._reload_runtime_state()
        if subtab:
            if mode == "settings" and target:
                STATE.set("control_center", f"subtab_{target}", subtab)
            elif mode == "popup" and target:
                STATE.set(target, "active_tab", subtab)

        try:
            self._clear_stale_active_file()
            win = ShellWindow(
                panel_id=target,
                mode=mode,
                anchor_x=anchor_x,
                kbd_launched=is_kbd,
                open_search=is_search,
                on_close_cb=lambda *_: self._close_active(),
            )
            wins = [win]
            if (
                mode == "popup"
                and bool(getattr(win.panel, "all_monitors", False))
                and os.environ.get("NC_UI_OFFSCREEN") != "1"
            ):
                disp = Gdk.Display.get_default()
                if disp is not None:
                    pri_mon = win._resolve_target_monitor()[0]
                    mons = disp.get_monitors()
                    n_mons = mons.get_n_items() if mons is not None else 0
                    for idx in range(n_mons):
                        mon = mons.get_item(idx)
                        if mon is not None and mon != pri_mon:
                            wins.append(
                                ShellWindow(
                                    panel_id=target,
                                    mode=mode,
                                    anchor_x=anchor_x,
                                    target_monitor=mon,
                                    is_secondary_clone=True,
                                    on_close_cb=lambda *_: self._close_active(),
                                )
                            )
            self._wins = wins
            self._active_mode = mode
            self._active_target = target
            self._set_popup_marker(target if (mode == "popup" and not win._is_centered_overlay()) else "")
            for w in wins:
                w.present()
            return {"ok": True, "action": "opened"}
        except Exception as exc:
            log.error(f"popup_daemon open failed ({mode}:{target}): {exc}")
            self._close_active()
            return {"ok": False, "error": str(exc)}

    def _serve_loop(self, srv: socket.socket) -> None:
        while not self.stop_evt.is_set():
            try:
                conn, _ = srv.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            with conn:
                try:
                    conn.settimeout(0.35)
                    raw = conn.recv(16384).decode("utf-8", errors="replace").splitlines()
                    line = raw[0].strip() if raw else ""
                    req = json.loads(line) if line else {}
                    if not isinstance(req, dict):
                        resp: dict[str, Any] = {"ok": False, "error": "payload must be JSON object"}
                    else:
                        done = threading.Event()
                        box: dict[str, Any] = {"resp": {"ok": False, "error": "timeout"}}

                        def _run() -> bool:
                            try:
                                box["resp"] = self._handle_on_main(req)
                            except Exception as exc:
                                box["resp"] = {"ok": False, "error": str(exc)}
                            finally:
                                done.set()
                            return False

                        GLib.idle_add(_run)
                        done.wait(timeout=2.5)
                        resp = box["resp"]
                except Exception as exc:
                    resp = {"ok": False, "error": str(exc)}
                try:
                    conn.sendall((json.dumps(resp, separators=(",", ":")) + "\n").encode("utf-8"))
                except OSError:
                    pass

    def start_socket(self) -> None:
        parent = os.path.dirname(self.sock_path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        try:
            if os.path.exists(self.sock_path):
                os.unlink(self.sock_path)
        except OSError:
            pass
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        srv.bind(self.sock_path)
        os.chmod(self.sock_path, 0o600)
        srv.listen(8)
        srv.settimeout(0.4)
        self._srv_sock = srv
        threading.Thread(target=self._serve_loop, args=(srv,), name="nc-ui-ipc", daemon=True).start()

    def shutdown(self) -> None:
        self.stop_evt.set()
        self._close_active()
        if self._srv_sock is not None:
            try:
                self._srv_sock.close()
            except OSError:
                pass
            self._srv_sock = None
        try:
            if os.path.exists(self.sock_path):
                os.unlink(self.sock_path)
        except OSError:
            pass


def run_daemon() -> int:
    _set_proc_name("nc-ui-daemon")
    lock_p = ui_lock_path()
    os.makedirs(os.path.dirname(lock_p), exist_ok=True)
    lock_fd = open(lock_p, "a+", encoding="utf-8")
    try:
        fcntl.flock(lock_fd.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        lock_fd.close()
        return 0

    if not Gtk.init_check():
        log.error("nc-ui-daemon: failed to initialize GTK4 display")
        lock_fd.close()
        return 1

    loop = GLib.MainLoop()
    daemon = PopupDaemon(loop, ui_socket_path())
    daemon.start_socket()

    def _on_sig() -> bool:
        daemon.stop_evt.set()
        if loop.is_running():
            loop.quit()
        return False

    GLib.unix_signal_add(GLib.PRIORITY_HIGH, signal.SIGTERM, _on_sig)
    GLib.unix_signal_add(GLib.PRIORITY_HIGH, signal.SIGINT, _on_sig)
    log.info(f"nc-ui-daemon listening on {daemon.sock_path} (pid={os.getpid()})")
    try:
        loop.run()
    finally:
        daemon.shutdown()
        try:
            fcntl.flock(lock_fd.fileno(), fcntl.LOCK_UN)
            lock_fd.close()
        except OSError:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(run_daemon())

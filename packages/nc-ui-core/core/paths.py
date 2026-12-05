#!/usr/bin/env python3
"""Centralized path resolution and PEP 420 multi-package bootstrapper for NC-UI."""

import os
import shutil
import subprocess
import sys

_PACKAGE_MARKERS = ("core", "ui", "panels", "bin", "config", "locales", "libexec", "utils", "assets", "share")


def _find_monorepo_root(start_file: str | None = None) -> str:
    seeds = []
    if start_file:
        seeds.append(os.path.dirname(os.path.realpath(start_file)))
    seeds.append(os.path.dirname(os.path.dirname(os.path.realpath(__file__))))
    for seed in seeds:
        cur = os.path.realpath(seed)
        while cur and cur != os.path.dirname(cur):
            if os.path.isdir(os.path.join(cur, "packages", "nc-ui-core")):
                return cur
            cur = os.path.dirname(cur)
    return ""


REPO_ROOT = _find_monorepo_root(__file__)

if REPO_ROOT:
    CORE_ROOT = os.path.join(REPO_ROOT, "packages", "nc-ui-core")
else:
    _here_pkg = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
    if os.path.isdir(os.path.join(_here_pkg, "locales")):
        CORE_ROOT = _here_pkg
    elif os.path.isdir("/usr/share/ncui/locales"):
        CORE_ROOT = "/usr/share/ncui"
    else:
        CORE_ROOT = _here_pkg


def _is_package_root(path: str) -> bool:
    if not os.path.isdir(path):
        return False
    return any(os.path.isdir(os.path.join(path, d)) for d in _PACKAGE_MARKERS)


_REMOTE_CWD_PREFIXES = ("/nas", "/mnt", "/run/media")


def safe_home_cwd() -> str:
    """Return a local directory safe from network/removable mount stalls (never `/nas`, `/mnt`, `/run/media`)."""
    try:
        home = os.path.expanduser("~")
        if home and home.startswith("/") and not home.startswith(_REMOTE_CWD_PREFIXES) and os.path.isdir(home):
            return home
    except Exception:
        pass
    return "/"


def ensure_safe_cwd() -> str:
    """Chdir long-lived daemons and UI launchers to a local directory so disconnected remote mounts cannot block them."""
    target = safe_home_cwd()
    try:
        os.chdir(target)
        os.environ["PWD"] = target
    except OSError:
        pass
    return target


_PKG_ROOTS_CACHE: tuple[tuple[str, str], list[str]] | None = None


def iter_package_roots() -> list[str]:
    """Return all active NC-UI package roots (monorepo packages/ or installed system dirs)."""
    global _PKG_ROOTS_CACHE
    cache_key = (str(CORE_ROOT or ""), str(REPO_ROOT or ""))
    if _PKG_ROOTS_CACHE is not None and _PKG_ROOTS_CACHE[0] == cache_key:
        return list(_PKG_ROOTS_CACHE[1])
    roots: list[str] = []
    seen: set[str] = set()

    def _add(p: str) -> None:
        if not p or not os.path.isdir(p):
            return
        rp = os.path.realpath(p)
        if rp not in seen:
            seen.add(rp)
            roots.append(rp)

    _add(CORE_ROOT)
    if REPO_ROOT:
        pkgs_dir = os.path.join(REPO_ROOT, "packages")
        if os.path.isdir(pkgs_dir):
            for name in sorted(os.listdir(pkgs_dir)):
                p = os.path.join(pkgs_dir, name)
                if not os.path.isdir(p) or name.startswith("."):
                    continue
                if _is_package_root(p):
                    _add(p)
                else:
                    for sub in sorted(os.listdir(p)):
                        sp = os.path.join(p, sub)
                        if not sub.startswith(".") and _is_package_root(sp):
                            _add(sp)
        _add(REPO_ROOT)

    if not REPO_ROOT:
        for sys_dir in ("/usr/lib/ncui", "/usr/share/ncui"):
            _add(sys_dir)
    _PKG_ROOTS_CACHE = (cache_key, list(roots))
    return roots


_FONTS_REGISTERED = False


def register_bundled_fonts() -> None:
    """Register bundled Nerd Font symbols with Fontconfig (process-local, zero system install needed)."""
    global _FONTS_REGISTERED
    if _FONTS_REGISTERED:
        return
    _FONTS_REGISTERED = True
    fdir = find_package_file("assets", "fonts")
    if not fdir or not os.path.isdir(fdir):
        return
    try:
        import ctypes
        fc = ctypes.CDLL("libfontconfig.so.1")
        fc.FcInit.restype = ctypes.c_int
        fc.FcInit()
        fc.FcConfigAppFontAddDir.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
        fc.FcConfigAppFontAddDir.restype = ctypes.c_int
        fc.FcConfigAppFontAddDir(None, os.fsencode(fdir))
    except Exception:
        pass


def bootstrap_sys_path(start_file: str | None = None) -> str:
    """Ensure all NC-UI package roots are on sys.path (PEP 420 namespace packages)."""
    global REPO_ROOT, CORE_ROOT
    if not REPO_ROOT and start_file:
        found = _find_monorepo_root(start_file)
        if found:
            REPO_ROOT = found
            CORE_ROOT = os.path.join(REPO_ROOT, "packages", "nc-ui-core")

    roots = [p for p in iter_package_roots() if os.path.isdir(p)]
    root_set = set(roots)
    sys.path[:] = roots + [
        p for p in sys.path
        if p not in root_set and (REPO_ROOT or p not in ("", "."))
    ]
    register_bundled_fonts()
    return CORE_ROOT


def find_package_file(*rel_parts: str) -> str:
    """Find the first existing file/dir matching rel_parts across NC-UI package roots and system dirs."""
    rel = os.path.join(*rel_parts)
    candidates: list[str] = [os.path.join(r, rel) for r in iter_package_roots()]
    candidates.extend([
        os.path.join("/usr/share/ncui", rel),
        os.path.join("/usr/lib/ncui", rel),
        os.path.join("/etc/ncui", rel),
    ])
    for cand in candidates:
        if os.path.exists(cand):
            return cand
    return ""


def find_all_package_files(*rel_parts: str) -> list[str]:
    """Return all unique existing realpaths matching rel_parts across package roots."""
    rel = os.path.join(*rel_parts)
    seen: set[str] = set()
    out: list[str] = []
    for root in iter_package_roots():
        cand = os.path.join(root, rel)
        if os.path.exists(cand):
            rp = os.path.realpath(cand)
            if rp not in seen:
                seen.add(rp)
                out.append(rp)
    return out


SYSTEM_PLUGIN_DIR = "/usr/share/ncui/plugins"


def get_user_plugin_dir() -> str:
    """Return the user-level drop-in directory for custom NC-UI plugins."""
    xdg_data = os.environ.get("XDG_DATA_HOME", "").strip() or os.path.expanduser("~/.local/share")
    return os.path.join(os.path.expanduser(xdg_data), "ncui", "plugins")


def get_system_plugin_dir() -> str:
    """Return the system-wide drop-in directory for custom NC-UI plugins."""
    return SYSTEM_PLUGIN_DIR


def iter_plugin_dirs() -> list[str]:
    """Return custom/optional plugin directories in discovery priority order (user overrides system)."""
    dirs = [get_user_plugin_dir(), get_system_plugin_dir()]
    if REPO_ROOT:
        for pdir in find_all_package_files("panels"):
            if os.path.isdir(pdir) and pdir not in dirs:
                dirs.append(pdir)
    return dirs


def iter_user_plugin_dirs() -> list[str]:
    """Compatibility alias returning custom plugin directories in priority order."""
    return iter_plugin_dirs()


def find_panel_file(filename: str) -> str:
    """Locate a panel module file across user/system custom plugins, /usr/lib/ncui/panels, and packages/."""
    for d in iter_plugin_dirs():
        plugin_path = os.path.join(d, filename)
        if os.path.isfile(plugin_path):
            return plugin_path
    hit = find_package_file("panels", filename)
    return hit if (hit and os.path.isfile(hit)) else ""


def find_bin(name: str, fallback_aliases: tuple[str, ...] = ()) -> str:
    """Locate an executable binary or script across PATH, /usr/bin, /usr/local/bin, and packages/*/bin."""
    names = (name,) + tuple(a for a in fallback_aliases if a)
    for n in names:
        for d in ("/usr/bin", "/usr/local/bin"):
            cand = os.path.join(d, n)
            if os.path.isfile(cand) and os.access(cand, os.X_OK):
                return cand
        for root in iter_package_roots():
            for sub in ("bin", "utils"):
                cand = os.path.join(root, sub, n)
                if os.path.isfile(cand) and os.access(cand, os.X_OK):
                    return cand
        w = shutil.which(n)
        if w and os.path.isfile(w) and os.access(w, os.X_OK):
            return w
    return ""


def find_libexec_helper(name: str) -> str:
    """Locate a privileged root helper source or installed binary across sbin/libexec/packages."""
    for root in iter_package_roots():
        cand = os.path.join(root, "libexec", "ncui", name)
        if os.path.isfile(cand):
            return cand
    for d in ("/usr/lib/ncui/sbin", "/usr/lib/ncui/libexec"):
        cand = os.path.join(d, name)
        if os.path.isfile(cand):
            return cand
    return ""


def resolve_script_path(script_name: str, fallback_alias: str = "") -> str:
    """Locate an NC-UI utility script or renamed binary across packages and system paths."""
    names = [script_name] + ([fallback_alias] if fallback_alias else [])
    for n in names:
        for root in iter_package_roots():
            for sub in ("utils", "bin", ""):
                cand = os.path.join(root, sub, n) if sub else os.path.join(root, n)
                if os.path.isfile(cand):
                    return cand
        for sys_cand in (
            f"/usr/share/ncui/utils/{n}",
            f"/usr/lib/ncui/utils/{n}",
            f"/usr/bin/{n}",
            f"/usr/local/bin/{n}",
            shutil.which(n) or "",
        ):
            if sys_cand and os.path.isfile(sys_cand):
                return sys_cand
    return script_name

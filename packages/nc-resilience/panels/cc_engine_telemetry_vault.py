#!/usr/bin/env python3
"""NC-UI Centralized Multi-NAS & Vault Engine (`panels/cc_engine_telemetry_vault.py`)."""

import os
import re
import subprocess
from core import probe
from core.i18n import t
from core.privileges import get_privileged_action
from core.resilience import (
    exec_priv_helper,
    expand_user_token,
    load_resilience_config,
    parse_vault_share,
    read_env_kv,
    run_helper_async,
)
from core.state import STATE
from ui.kit import set_feedback, start_inline_input
from ui.markup import format_bytes_short

_FIELD_SPECS = {
    "vault_name_open": ("name", 48, r"^[^\"\\]{0,48}$"),
    "vault_host_open": ("host", 64, r"^[a-zA-Z0-9_.:-]{0,64}$"),
    "vault_port_open": ("port", 5, r"^([0-9]{1,5})?$"),
    "vault_mp_open": ("mountpoint", 96, r"^/[a-zA-Z0-9_./{}$-]{1,96}$"),
    "vault_shares_open": ("shares", 160, r"^[a-zA-Z0-9_.,:/{}$-]{0,160}$"),
    "vault_symdir_open": ("user_symlink_dir", 64, r"^(~/[a-zA-Z0-9_./{}$-]{1,62}|/[a-zA-Z0-9_./{}$-]{1,63})?$"),
    "vault_mopts_open": ("mount_opts", 96, r"^[a-zA-Z0-9_.,=:/-]{0,96}$"),
    "vault_user_open": ("ssh_user", 32, r"^[a-zA-Z0-9_.-]{0,32}$"),
    "vault_rpath_open": ("remote_path", 80, r"^(/[a-zA-Z0-9_./-]{1,80})?$"),
    "vault_subdir_open": ("backup_root_subdir", 80, r"^[a-zA-Z0-9_./-]{1,80}$"),
    "vault_pkgdir_open": ("pkglist_subdir", 80, r"^[a-zA-Z0-9_./-]{1,80}$"),
    "vault_alias_open": ("sys_alias", 16, r"^[a-z0-9_-]{1,16}$"),
    "vault_folder_open": ("sys_folder", 48, r"^[a-zA-Z0-9_.-]{1,48}$"),
}

_ENUM_CFG_FIELDS = {
    "protocol": ("smb", "nfs", "ssh", "local"),
    "mount_visibility": ("symlink", "filemanager", "both", "none"),
    "smb_version": ("auto", "3.1.1", "3.0", "2.1", "2.0", "1.0"),
}

_PROF_ID_RE = re.compile(r"^(?:vault|nas\.[a-z0-9][a-z0-9_-]{0,23})$")


def _read_mountinfo_map() -> dict[str, str]:
    """Return `{mountpoint: fstype}` parsed from `/proc/self/mountinfo` (zero fork)."""
    out: dict[str, str] = {}
    try:
        with open("/proc/self/mountinfo", "r", encoding="utf-8", errors="ignore") as f:
            for ln in f:
                if " - " not in ln:
                    continue
                left, right = ln.split(" - ", 1)
                lparts = left.split()
                rparts = right.split()
                if len(lparts) >= 5 and rparts:
                    mp = lparts[4].replace("\\040", " ").replace("\\011", "\t").replace("\\134", "\\")
                    out[mp] = rparts[0].lower()
    except Exception:
        pass
    return out


def _detect_trust_state(hw_uuid: str) -> str:
    live_uuid = ""
    try:
        if os.path.isfile("/sys/class/dmi/id/product_uuid"):
            with open("/sys/class/dmi/id/product_uuid", "r", encoding="utf-8", errors="ignore") as f:
                live_uuid = f.read().strip().lower()
    except Exception:
        pass
    cfg_uuid = str(hw_uuid or "").strip().lower()
    if cfg_uuid and live_uuid and cfg_uuid != live_uuid:
        return "UNTRUSTED"
    origin_env = read_env_kv(os.environ.get("NC_RECOVERY_ORIGIN_FILE", "/etc/ncui/recovery-origin.env"))
    if os.path.isdir("/run/recovery-ram/upper") or origin_env.get("NC_RECOVERY_IMAGE") == "1":
        return "RECOVERY"
    return "TRUSTED"


def _stat_usage(path: str) -> tuple[int, int, str]:
    try:
        st = os.statvfs(path)
        tot = int(st.f_blocks) * int(st.f_frsize)
        if tot <= 0:
            return 0, 0, "-"
        used = max(0, tot - int(st.f_bfree) * int(st.f_frsize))
        return used, tot, f"{format_bytes_short(used)}/{format_bytes_short(tot)}"
    except OSError:
        return 0, 0, "-"


def _default_creds_path(profile_id: str) -> str:
    if profile_id == "vault":
        return "/etc/samba/nas-cred"
    return f"/etc/samba/nas-cred-{profile_id.split('.', 1)[1]}"


def get_all_nas_profiles(res_cfg: dict | None = None) -> list[dict]:
    """Return ordered list of configured NAS profiles (Vault first, then `[nas.<id>]`)."""
    cfg = res_cfg if res_cfg is not None else load_resilience_config()
    vcfg = cfg.get("vault", {})
    v_label = str(vcfg.get("name") or "").strip() or str(vcfg.get("host") or "").strip() or "Vault"
    out = [{"id": "vault", "label": v_label, "is_vault": True, "cfg": vcfg}]
    for nid, ncfg in sorted((cfg.get("nas") or {}).items()):
        pid = f"nas.{nid}"
        n_label = str(ncfg.get("name") or "").strip() or nid
        out.append({"id": pid, "label": n_label, "is_vault": False, "cfg": ncfg})
    return out


def probe_nas_profile(
    profile_id: str,
    vcfg: dict,
    icfg: dict,
    *,
    is_vault: bool = True,
    mounted_map: dict[str, str] | None = None,
) -> dict:
    """Zero-fork probe of a NAS profile (`[vault]` or `[nas.<id>]`) across SMB/NFS/SSH/Local."""
    proto = str(vcfg.get("protocol") or "smb").lower()
    host = str(vcfg.get("host") or "")
    def_mp = "/nas" if is_vault else f"/nas/{profile_id.split('.', 1)[-1]}"
    mp = expand_user_token(str(vcfg.get("mountpoint") or def_mp)).rstrip("/") or def_mp
    vis = str(vcfg.get("mount_visibility") or "symlink").lower()
    sym_raw = str(vcfg.get("user_symlink_dir") or "")
    sym_dir = expand_user_token(sym_raw).rstrip("/") if sym_raw else ""
    shares_cfg = [str(s) for s in (vcfg.get("shares") or []) if str(s).strip()]
    am_cfg = [str(s).strip() for s in (vcfg.get("automount_shares") or []) if str(s).strip()]
    am_set = set(am_cfg)
    am_master = bool(vcfg.get("automount", False))

    if mounted_map is None:
        mounted_map = _read_mountinfo_map()
    base = mp
    active: list[str] = []
    share_rows: list[dict] = []

    if proto in ("smb", "nfs"):
        nas_hits: list[str] = []
        run_hits: list[str] = []
        for idx, spec in enumerate(shares_cfg):
            rem, tgt_mp = parse_vault_share(spec, mp)
            lbl = os.path.basename(tgt_mp) or rem.rsplit("/", 1)[-1] or spec
            def_sh_mp = os.path.join(mp, rem.rstrip("/").rsplit("/", 1)[-1] or lbl)
            run_mp = f"/run/nas/{lbl}"
            in_tgt = tgt_mp in mounted_map
            in_run = run_mp in mounted_map
            is_m = in_tgt or in_run
            act_mp = run_mp if (in_run and not in_tgt) else tgt_mp
            fs_t = mounted_map.get(act_mp, "")
            used_b, tot_b, usage_s = _stat_usage(act_mp) if is_m else (0, 0, "-")
            sym_p = os.path.join(sym_dir, lbl) if (sym_dir and vis in ("symlink", "both")) else ""
            sym_ok = bool(sym_p and os.path.islink(sym_p))
            is_auto = (spec in am_set) or (rem in am_set)
            if in_tgt:
                nas_hits.append(lbl)
            elif in_run:
                run_hits.append(lbl)
            share_rows.append({
                "idx": idx,
                "raw_spec": spec,
                "remote": rem,
                "target_mp": act_mp,
                "default_mp": def_sh_mp,
                "label": lbl,
                "is_custom_mp": (":/" in spec),
                "mounted": is_m,
                "automount": is_auto,
                "fs_type": fs_t,
                "used_bytes": used_b,
                "total_bytes": tot_b,
                "usage_str": usage_s,
                "symlink_path": sym_p,
                "symlink_ok": sym_ok,
            })
        if run_hits and not nas_hits:
            base = "/run/nas"
            active = run_hits
        else:
            active = nas_hits
        mounted = bool(active)
        cnt = len(active)
        tot = max(1, len(shares_cfg))
        am_count = sum(1 for r in share_rows if r["automount"])
    elif proto == "ssh":
        is_fused = mp in mounted_map
        is_staged = os.path.isfile(os.path.join(mp, ".ncui_ssh_mounted"))
        mounted = bool(is_fused or is_staged)
        cnt = 1 if mounted else 0
        tot = 1
        active = ["sshfs" if is_fused else "rsync"] if mounted else []
        am_count = 1 if am_master else 0
    else:
        mounted = os.path.isdir(mp)
        cnt = 1 if mounted else 0
        tot = 1
        active = ["local"] if mounted else []
        am_count = 1 if am_master else 0

    creds_path = str(vcfg.get("smb_creds_file") or _default_creds_path(profile_id))
    if creds_path.lower() == "guest":
        creds_mode = "guest"
    elif os.path.isfile(creds_path):
        creds_mode = "saved"
    else:
        creds_mode = "missing"

    priv_v = get_privileged_action("vault_mount")
    priv_h = get_privileged_action("hanoi_sync")
    backup_sub = str(vcfg.get("backup_root_subdir") or "ncui-vault").strip("/") if is_vault else ""
    pkg_sub = str(vcfg.get("pkglist_subdir") or f"{backup_sub}/pkglists").strip("/") if is_vault else ""
    disp_name = str(vcfg.get("name") or "").strip() or (host or "Vault" if is_vault else profile_id.split(".", 1)[-1])
    return {
        "profile_id": profile_id,
        "name": disp_name,
        "is_vault": is_vault,
        "mounted": mounted,
        "count": cnt,
        "total": tot,
        "base": base,
        "shares": active,
        "shares_cfg": shares_cfg,
        "share_rows": share_rows,
        "automount": am_master,
        "automount_shares": am_cfg,
        "automount_count": am_count,
        "protocol": proto,
        "host": host,
        "port": str(vcfg.get("port") or ""),
        "mount_visibility": vis,
        "user_symlink_dir": sym_raw,
        "smb_version": str(vcfg.get("smb_version") or "auto"),
        "mount_opts": str(vcfg.get("mount_opts") or ""),
        "ssh_user": str(vcfg.get("ssh_user") or ""),
        "remote_path": str(vcfg.get("remote_path") or ""),
        "backup_root": os.path.join(base, backup_sub) if is_vault else "",
        "pkglist_dir": os.path.join(base, pkg_sub) if is_vault else "",
        "backup_root_subdir": backup_sub,
        "pkglist_subdir": pkg_sub,
        "smb_creds_file": creds_path,
        "creds_mode": creds_mode,
        "trust_state": _detect_trust_state(icfg.get("hw_uuid", "")),
        "sys_alias": str(icfg.get("sys_alias") or ""),
        "sys_folder": str(icfg.get("sys_folder") or ""),
        "priv_vault_ok": bool(priv_v and priv_v.check_installed()),
        "priv_hanoi_ok": bool(priv_h and priv_h.check_installed()),
    }


def probe_vault_status() -> dict:
    """Zero-fork probe of the designated Vault (`[vault]`) profile."""
    res_cfg = load_resilience_config()
    return probe_nas_profile("vault", res_cfg["vault"], res_cfg["identity"], is_vault=True)


def is_vault_mounted() -> bool:
    return probe_vault_status()["mounted"]


def _get_active_profile_id(res_cfg: dict | None = None) -> str:
    cfg = res_cfg if res_cfg is not None else load_resilience_config()
    profiles = get_all_nas_profiles(cfg)
    valid_ids = {p["id"] for p in profiles}
    raw = str(STATE.get("system", "vault_active_profile", "vault") or "vault").strip().lower()
    if raw not in valid_ids:
        raw = "vault"
        STATE.set("system", "vault_active_profile", "vault")
    return raw


def _probe_active_nas(res_cfg: dict | None = None) -> tuple[dict, dict, str]:
    cfg = res_cfg if res_cfg is not None else load_resilience_config()
    pid = _get_active_profile_id(cfg)
    if pid == "vault":
        nas_d = probe_nas_profile("vault", cfg["vault"], cfg["identity"], is_vault=True)
        return cfg, nas_d, pid
    nid = pid.split(".", 1)[1]
    ncfg = (cfg.get("nas") or {}).get(nid, {})
    nas_d = probe_nas_profile(pid, ncfg, cfg["identity"], is_vault=False)
    return cfg, nas_d, pid


def collect_vault_page_data() -> dict:
    res_cfg, nas, active_pid = _probe_active_nas()
    mounted_map = _read_mountinfo_map()
    prof_summaries: list[dict] = []
    for p in get_all_nas_profiles(res_cfg):
        st_p = (
            nas
            if p["id"] == active_pid
            else probe_nas_profile(p["id"], p["cfg"], res_cfg["identity"], is_vault=p["is_vault"], mounted_map=mounted_map)
        )
        prof_summaries.append({
            "id": p["id"],
            "label": p["label"],
            "is_vault": p["is_vault"],
            "mounted": st_p["mounted"],
            "automount": st_p["automount"],
            "host": st_p["host"],
        })

    rows = nas["share_rows"]
    sel_idx = int(STATE.get("system", "vault_sel_share_idx", 0) or 0)
    if not rows:
        sel_idx = -1
    elif sel_idx < 0 or sel_idx >= len(rows):
        sel_idx = 0
        STATE.set("system", "vault_sel_share_idx", 0)
    vcfg = res_cfg["vault"] if active_pid == "vault" else res_cfg["nas"].get(active_pid.split(".", 1)[1], {})
    return {
        "profiles": prof_summaries,
        "active_profile_id": active_pid,
        "nas": nas,
        "vault_cfg": vcfg,
        "ident_cfg": res_cfg["identity"],
        "vault_busy": str(STATE.get("system", "vault_busy", "") or ""),
        "selected_share_idx": sel_idx,
        "confirm_rm_idx": int(STATE.get("system", "vault_confirm_rm_idx", -1)),
        "confirm_rm_nas": (str(STATE.get("system", "vault_confirm_rm_nas", "") or "") == active_pid),
        "has_xdg_open": probe.has_bin("xdg-open"),
    }


def prompt_smb_user(cc_panel, profile_id: str = "") -> None:
    cfg = load_resilience_config()
    pid = profile_id or _get_active_profile_id(cfg)
    if pid == "vault":
        nas = probe_nas_profile("vault", cfg["vault"], cfg["identity"], is_vault=True)
    else:
        nas = probe_nas_profile(pid, (cfg.get("nas") or {}).get(pid.split(".", 1)[1], {}), cfg["identity"], is_vault=False)
    host = nas.get("host") or nas.get("name") or "NAS"
    cc_panel.request_prompt(
        f"cc_sys_smb_user|{pid}",
        t("cc_system.prompt_smb_user", p0=host),
        nas.get("ssh_user") or "",
        title=t("cc_system.prompt_smb_user_title"),
        required=True,
    )


def _run_profile_op(cc_panel, profile_id: str, op: str, fields: dict | None = None, ok_msg: str | None = None) -> tuple[bool, str]:
    lines = [f"op={op}", f"profile={profile_id}"]
    for k, v in (fields or {}).items():
        lines.append(f"{k}={v}")
    opened, rc, out = exec_priv_helper(
        cc_panel, "nc-vault", "vault_mount", ["profile-op-stdin"], stdin_data="\n".join(lines) + "\n", timeout=10.0
    )
    if not opened:
        if rc == 0:
            if ok_msg:
                set_feedback("system", True, ok_msg)
        else:
            msg_s = (out.splitlines()[-1] if out else "error")[:140]
            set_feedback("system", False, t("cc_system.vault_fb_err", p0=msg_s))
    return (rc == 0 and not opened), out


def commit_nas_config(cc_panel, profile_id: str, key: str, val: str, ok_msg: str | None = None) -> bool:
    return commit_nas_configs(cc_panel, profile_id, {key: val}, ok_msg=ok_msg)


def commit_nas_configs(cc_panel, profile_id: str, updates: dict[str, str], ok_msg: str | None = None) -> bool:
    fields = {f"set_{k}": str(v) for k, v in updates.items()}
    summary = ", ".join(f"{k}={v or '-'}" for k, v in updates.items())
    ok, _ = _run_profile_op(
        cc_panel,
        profile_id,
        "config",
        fields,
        ok_msg=ok_msg or t("cc_system.vault_fb_cfg_saved", p0=f"[{profile_id}] {summary}"),
    )
    return ok


def commit_vault_config(cc_panel, key: str, val: str, ok_msg: str | None = None) -> bool:
    return commit_nas_config(cc_panel, "vault", key, val, ok_msg=ok_msg)


def save_shares_list(cc_panel, shares: list[str], ok_msg: str | None = None, *, profile_id: str = "vault") -> bool:
    csv_val = ",".join(str(s).strip() for s in shares if str(s).strip())
    return commit_nas_config(cc_panel, profile_id, "shares", csv_val, ok_msg=ok_msg)


def _clear_hanoi_caches() -> None:
    STATE.set("system", "hanoi_list_items", None)
    STATE.set("system", "hanoi_hist_items", None)
    STATE.set("system", "pkglist_items", None)
    STATE.set("system", "hanoi_versions_map", {})


def trigger_nas_action(
    cc_panel,
    profile_id: str,
    action: str,
    *,
    share: str = "",
    on_mounted_cb=None,
) -> None:
    busy_lbl = {
        "mount": "MOUNT",
        "remount": "REMOUNT",
        "umount": "UMOUNT",
        "mount-share": "MOUNT",
        "umount-share": "UMOUNT",
        "ssh-push": "PUSH",
    }.get(action, "NAS")
    tmo = 25.0 if "umount" in action else 30.0
    stdin_lines = [f"op={action}", f"profile={profile_id}"]
    if share:
        stdin_lines.append(f"share={share}")

    def _on_done(opened: bool, rc: int, out: str):
        if opened:
            return
        if action in ("mount", "remount", "mount-share") and (rc == 10 or "CREDENTIALS_REQUIRED" in out):
            prompt_smb_user(cc_panel, profile_id=profile_id)
            return
        if rc == 0:
            if profile_id == "vault":
                _clear_hanoi_caches()
            if action == "umount":
                set_feedback("system", True, t("cc_system.vault_fb_unmounted"))
            elif action == "umount-share":
                set_feedback("system", True, t("cc_system.vault_fb_share_unmounted", p0=share))
            elif action == "mount-share":
                set_feedback("system", True, t("cc_system.vault_fb_share_mounted", p0=share))
                if callable(on_mounted_cb):
                    on_mounted_cb()
            elif action == "ssh-push":
                set_feedback("system", True, t("cc_system.vault_fb_ssh_pushed"))
            else:
                _, nas_now, _ = _probe_active_nas()
                set_feedback("system", True, t("cc_system.vault_fb_mounted", p0=nas_now["base"]))
                if callable(on_mounted_cb):
                    on_mounted_cb()
        else:
            msg_s = (out.splitlines()[-1] if out else "error")[:140]
            set_feedback("system", False, t("cc_system.vault_fb_err", p0=msg_s))

    run_helper_async(
        cc_panel,
        "vault_busy",
        busy_lbl,
        "nc-vault",
        "vault_mount",
        ["profile-op-stdin"],
        stdin_data="\n".join(stdin_lines) + "\n",
        timeout=tmo,
        on_done=_on_done,
    )


def trigger_vault_mount_action(cc_panel, action: str, on_mounted_cb=None) -> None:
    trigger_nas_action(cc_panel, "vault", action, on_mounted_cb=on_mounted_cb)


def _valid_vault_field(key: str, pattern: str, val: str) -> bool:
    s = val.strip()
    if ".." in s or not re.match(pattern, s):
        return False
    if key == "port" and s:
        return s.isdigit() and 1 <= int(s) <= 65535
    return True


def _open_folder_detached(path: str) -> None:
    if not path or not os.path.isdir(path) or not probe.has_bin("xdg-open"):
        set_feedback("system", False, t("cc_system.vault_fb_open_err", p0=path or "-"))
        return
    try:
        subprocess.Popen(
            ["xdg-open", path],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except Exception as e:
        set_feedback("system", False, t("cc_system.vault_fb_open_err", p0=str(e)[:100]))


def _toggle_share_automount(
    cc_panel, pid: str, nas: dict, idx: int, enabling: bool | None = None
) -> None:
    rows = nas["share_rows"]
    if not (0 <= idx < len(rows)):
        return
    row = rows[idx]
    rem = row["remote"]
    raw_spec = row["raw_spec"]
    cur_state = bool(row["automount"])
    target = (not cur_state) if enabling is None else bool(enabling)
    if target == cur_state and not (target and not nas["automount"]):
        return
    cur_list = list(nas["automount_shares"])
    new_list = [x for x in cur_list if x != raw_spec and x != rem]
    if target:
        new_list.append(raw_spec)
    updates = {"automount_shares": ",".join(new_list)}
    if target and not nas["automount"]:
        updates["automount"] = "true"
    msg = t("cc_system.vault_fb_share_auto_on" if target else "cc_system.vault_fb_share_auto_off", p0=rem)
    commit_nas_configs(cc_panel, pid, updates, ok_msg=msg)


def handle_vault_link(cc_panel, uri: str, on_mounted_cb=None) -> bool:
    if not uri.startswith("cc_sys:"):
        return False
    act = uri[len("cc_sys:"):]
    res_cfg, nas, pid = _probe_active_nas()

    if act == "mount_nas":
        trigger_nas_action(cc_panel, pid, "mount", on_mounted_cb=on_mounted_cb)
        return True
    if act == "nas_remount":
        trigger_nas_action(cc_panel, pid, "remount", on_mounted_cb=on_mounted_cb)
        return True
    if act == "nas_umount":
        trigger_nas_action(cc_panel, pid, "umount")
        return True
    if act == "vault_ssh_push":
        trigger_nas_action(cc_panel, pid, "ssh-push")
        return True
    if act == "vault_goto_tab":
        if hasattr(cc_panel, "set_section") and getattr(cc_panel, "section", "") != "telemetry":
            cc_panel.set_section("telemetry")
        if hasattr(cc_panel, "set_subtab"):
            cc_panel.set_subtab("vault")
        return True
    if act.startswith("nas_sel:"):
        cand = act.split(":", 1)[1].strip().lower()
        valid_ids = {p["id"] for p in get_all_nas_profiles(res_cfg)}
        if cand in valid_ids:
            STATE.set("system", "vault_active_profile", cand)
            STATE.set("system", "vault_sel_share_idx", 0)
            STATE.set("system", "vault_confirm_rm_idx", -1)
            STATE.set("system", "vault_confirm_rm_nas", "")
        return True
    if act == "nas_add":
        cc_panel.request_prompt(
            "cc_sys_nas_add_name",
            t("cc_system.vault_prompt_nas_add_lbl"),
            "",
            title=t("cc_system.vault_prompt_nas_add_title"),
            required=True,
        )
        return True
    if act.startswith("nas_set_vault:"):
        target_p = act.split(":", 1)[1].strip().lower()
        if target_p and target_p != "vault" and _PROF_ID_RE.match(target_p):
            ok, _ = _run_profile_op(
                cc_panel,
                target_p,
                "set-vault",
                ok_msg=t("cc_system.vault_fb_set_vault_ok", p0=target_p.split(".", 1)[-1]),
            )
            if ok:
                _clear_hanoi_caches()
                STATE.set("system", "vault_active_profile", "vault")
                STATE.set("system", "vault_sel_share_idx", 0)
                STATE.set("system", "vault_confirm_rm_nas", "")
        return True
    if act.startswith("nas_rm_ask:"):
        cand = act.split(":", 1)[1].strip().lower()
        if cand and cand != "vault":
            STATE.set("system", "vault_confirm_rm_nas", cand)
        return True
    if act == "nas_rm_cancel":
        STATE.set("system", "vault_confirm_rm_nas", "")
        return True
    if act.startswith("nas_rm_do:"):
        target_p = act.split(":", 1)[1].strip().lower()
        STATE.set("system", "vault_confirm_rm_nas", "")
        if target_p and target_p != "vault" and _PROF_ID_RE.match(target_p):
            ok, _ = _run_profile_op(
                cc_panel,
                target_p,
                "remove-nas",
                ok_msg=t("cc_system.vault_fb_nas_removed", p0=target_p.split(".", 1)[-1]),
            )
            if ok:
                STATE.set("system", "vault_active_profile", "vault")
                STATE.set("system", "vault_sel_share_idx", 0)
        return True
    if act.startswith("nas_automount:"):
        arg = act.split(":", 1)[1]
        if arg in ("0", "1"):
            en = (arg == "1")
            commit_nas_config(
                cc_panel,
                pid,
                "automount",
                "true" if en else "false",
                ok_msg=t("cc_system.vault_fb_nas_am_on" if en else "cc_system.vault_fb_nas_am_off", p0=nas["name"]),
            )
        return True
    if act == "vault_creds_auth":
        prompt_smb_user(cc_panel, profile_id=pid)
        return True
    if act.startswith("vault_creds_mode:"):
        mode = act.split(":", 1)[1]
        if mode in ("guest", "file"):
            target = "guest" if mode == "guest" else _default_creds_path(pid)
            commit_nas_config(cc_panel, pid, "smb_creds_file", target)
        return True
    if act.startswith("vault_cfg:") and ":" in act[len("vault_cfg:"):]:
        k, v = act[len("vault_cfg:"):].split(":", 1)
        if k in _ENUM_CFG_FIELDS and v in _ENUM_CFG_FIELDS[k]:
            commit_nas_config(cc_panel, pid, k, v)
        return True
    if act in _FIELD_SPECS:
        vcfg = res_cfg["vault"] if pid == "vault" else res_cfg["nas"].get(pid.split(".", 1)[1], {})
        icfg = res_cfg["identity"]
        cfg_k, ml, pat = _FIELD_SPECS[act]
        if cfg_k in ("backup_root_subdir", "pkglist_subdir", "sys_alias", "sys_folder") and pid != "vault":
            return True
        if cfg_k == "shares":
            init_v = ",".join(str(s) for s in (vcfg.get("shares") or []))
        elif cfg_k in ("sys_alias", "sys_folder"):
            init_v = icfg.get(cfg_k, "")
        else:
            init_v = vcfg.get(cfg_k, "")

        def _commit_field(new_val: str, prof=pid, key=cfg_k, pattern=pat):
            val_s = new_val.strip()
            if not _valid_vault_field(key, pattern, val_s):
                set_feedback("system", False, t("cc_system.vault_fb_err", p0=f"{key}={val_s}"))
                return
            commit_nas_config(cc_panel, prof, key, val_s)

        start_inline_input(
            act[:-5],
            shell=cc_panel.shell,
            trigger_uri=uri,
            initial_text=str(init_v),
            max_len=ml,
            strip_leading_hash=False,
            uppercase=False,
            validator=lambda s, k=cfg_k, p=pat: _valid_vault_field(k, p, s),
            on_commit=_commit_field,
        )
        return True
    if act == "vault_share_add":
        cc_panel.request_prompt(
            f"cc_sys_vault_share_add|{pid}",
            t("cc_system.vault_prompt_share_lbl"),
            "",
            title=t("cc_system.vault_prompt_share_title"),
            required=True,
        )
        return True
    if act.startswith("vault_share_sel:"):
        try:
            idx = int(act.split(":", 1)[1])
        except ValueError:
            idx = 0
        STATE.set("system", "vault_sel_share_idx", idx)
        STATE.set("system", "vault_confirm_rm_idx", -1)
        return True
    if act.startswith("vault_share_auto_set:") and act.count(":") >= 2:
        parts = act.split(":")
        try:
            idx = int(parts[1])
        except ValueError:
            return True
        if parts[2] in ("0", "1"):
            _toggle_share_automount(cc_panel, pid, nas, idx, enabling=(parts[2] == "1"))
        return True
    if act.startswith("vault_share_auto:"):
        try:
            idx = int(act.split(":", 1)[1])
        except ValueError:
            return True
        _toggle_share_automount(cc_panel, pid, nas, idx)
        return True
    if act == "vault_share_auto_all":
        all_specs = [r["raw_spec"] for r in nas["share_rows"]]
        commit_nas_configs(
            cc_panel,
            pid,
            {"automount": "true", "automount_shares": ",".join(all_specs)},
            ok_msg=t("cc_system.vault_fb_shares_auto_all", p0=len(all_specs), p1=nas["name"]),
        )
        return True
    if act == "vault_share_auto_none":
        commit_nas_config(
            cc_panel,
            pid,
            "automount_shares",
            "",
            ok_msg=t("cc_system.vault_fb_shares_auto_none", p0=nas["name"]),
        )
        return True
    if act.startswith("vault_share_mount:"):
        try:
            idx = int(act.split(":", 1)[1])
        except ValueError:
            return True
        rows = nas["share_rows"]
        if 0 <= idx < len(rows):
            trigger_nas_action(cc_panel, pid, "mount-share", share=rows[idx]["raw_spec"], on_mounted_cb=on_mounted_cb)
        return True
    if act.startswith("vault_share_umount:"):
        try:
            idx = int(act.split(":", 1)[1])
        except ValueError:
            return True
        rows = nas["share_rows"]
        if 0 <= idx < len(rows):
            trigger_nas_action(cc_panel, pid, "umount-share", share=rows[idx]["raw_spec"])
        return True
    if act.startswith("vault_share_edit_mp:"):
        try:
            idx = int(act.split(":", 1)[1])
        except ValueError:
            return True
        rows = nas["share_rows"]
        if not (0 <= idx < len(rows)):
            return True
        row = rows[idx]
        cur_mp_raw = row["raw_spec"].split(":/", 1)[1] if ":/" in row["raw_spec"] else row["target_mp"]
        init_mp = ("/" + cur_mp_raw) if (":/" in row["raw_spec"]) else row["target_mp"]
        pat = r"^(/[a-zA-Z0-9_./{}$-]{1,96})?$"

        def _commit_mp(new_val: str, prof=pid, i=idx, rem=row["remote"], old_spec=row["raw_spec"], def_mp=row["default_mp"]):
            val_s = new_val.strip().rstrip("/")
            if val_s and (".." in val_s or not re.match(pat, val_s)):
                set_feedback("system", False, t("cc_system.vault_fb_err", p0=val_s))
                return
            _, cur_nas, _ = _probe_active_nas()
            shares = list(cur_nas["shares_cfg"])
            if not (0 <= i < len(shares)):
                return
            new_spec = rem if (not val_s or val_s == def_mp) else f"{rem}:{val_s}"
            shares[i] = new_spec
            updates = {"shares": ",".join(shares)}
            am_cur = list(cur_nas["automount_shares"])
            if old_spec in am_cur:
                updates["automount_shares"] = ",".join(new_spec if x == old_spec else x for x in am_cur)
            if commit_nas_configs(cc_panel, prof, updates, ok_msg=t("cc_system.vault_fb_share_updated", p0=rem, p1=val_s or def_mp)):
                if cc_panel.shell:
                    cc_panel.shell.refresh_view()

        start_inline_input(
            "vault_share_mp",
            shell=cc_panel.shell,
            trigger_uri=uri,
            initial_text=init_mp,
            max_len=96,
            strip_leading_hash=False,
            uppercase=False,
            validator=lambda s, p=pat: ".." not in s and bool(re.match(p, s.strip())),
            on_commit=_commit_mp,
        )
        return True
    if act.startswith("vault_share_reset_mp:"):
        try:
            idx = int(act.split(":", 1)[1])
        except ValueError:
            return True
        shares = list(nas["shares_cfg"])
        rows = nas["share_rows"]
        if 0 <= idx < len(shares):
            old_spec = shares[idx]
            rem = rows[idx]["remote"]
            shares[idx] = rem
            updates = {"shares": ",".join(shares)}
            am_cur = list(nas["automount_shares"])
            if old_spec in am_cur:
                updates["automount_shares"] = ",".join(rem if x == old_spec else x for x in am_cur)
            commit_nas_configs(cc_panel, pid, updates, ok_msg=t("cc_system.vault_fb_share_updated", p0=rem, p1=rows[idx]["default_mp"]))
        return True
    if act.startswith("vault_share_rm_ask:"):
        try:
            STATE.set("system", "vault_confirm_rm_idx", int(act.split(":", 1)[1]))
        except ValueError:
            pass
        return True
    if act == "vault_share_rm_cancel":
        STATE.set("system", "vault_confirm_rm_idx", -1)
        return True
    if act.startswith("vault_share_rm_do:"):
        try:
            idx = int(act.split(":", 1)[1])
        except ValueError:
            return True
        STATE.set("system", "vault_confirm_rm_idx", -1)
        shares = list(nas["shares_cfg"])
        if 0 <= idx < len(shares):
            removed = shares.pop(idx)
            rem_only = parse_vault_share(removed, nas["base"])[0]
            new_am = [x for x in nas["automount_shares"] if x != removed and x != rem_only]
            updates = {"shares": ",".join(shares), "automount_shares": ",".join(new_am)}
            if commit_nas_configs(cc_panel, pid, updates, ok_msg=t("cc_system.vault_fb_share_removed", p0=removed)):
                STATE.set("system", "vault_sel_share_idx", max(0, min(idx, len(shares) - 1)) if shares else -1)
        return True
    if act == "vault_open_base":
        _open_folder_detached(nas["base"])
        return True
    if act.startswith("vault_open_fm:"):
        try:
            idx = int(act.split(":", 1)[1])
        except ValueError:
            return True
        rows = nas["share_rows"]
        if 0 <= idx < len(rows):
            _open_folder_detached(rows[idx]["target_mp"])
        return True
    return False


def handle_vault_prompt(cc_panel, action_id: str, text: str, on_mounted_cb=None) -> bool:
    if action_id == "cc_sys_nas_add_name":
        disp = str(text or "").strip()
        if not disp:
            return True
        slug = re.sub(r"[^a-z0-9_-]+", "-", disp.lower()).strip("-")[:24]
        if not slug or slug == "vault" or '"' in disp or "\\" in disp:
            set_feedback("system", False, t("cc_system.vault_fb_err", p0=disp))
            return True
        ok, out = _run_profile_op(
            cc_panel,
            f"nas.{slug}",
            "add-nas",
            {"id": slug, "name": disp},
            ok_msg=t("cc_system.vault_fb_nas_added", p0=disp),
        )
        if ok:
            STATE.set("system", "vault_active_profile", f"nas.{slug}")
            STATE.set("system", "vault_sel_share_idx", 0)
        return True

    if action_id == "cc_sys_smb_user" or action_id.startswith("cc_sys_smb_user|"):
        pid = action_id.split("|", 1)[1] if "|" in action_id else "vault"
        smb_u = str(text or "").strip()
        if not smb_u:
            return True
        cfg = load_resilience_config()
        vcfg = cfg["vault"] if pid == "vault" else (cfg.get("nas") or {}).get(pid.split(".", 1)[1], {})
        nas = probe_nas_profile(pid, vcfg, cfg["identity"], is_vault=(pid == "vault"))
        host = nas.get("host") or nas.get("name") or "NAS"
        creds_f = nas.get("smb_creds_file") or _default_creds_path(pid)
        cc_panel.request_prompt(
            f"cc_sys_smb_pass|{pid}|{smb_u}",
            t("cc_system.prompt_smb_pass", p0=smb_u, p1=host, p2=creds_f),
            "",
            secret=True,
            title=t("cc_system.prompt_smb_pass_title"),
            required=True,
        )
        return True

    if action_id.startswith("cc_sys_smb_pass|"):
        parts = action_id.split("|")
        if len(parts) >= 3:
            pid, smb_u = parts[1], parts[2]
        else:
            pid, smb_u = "vault", parts[1]
        smb_p = str(text or "")
        if not smb_u or not smb_p:
            return True

        def _on_creds(opened: bool, rc: int, out: str):
            if opened:
                return
            if rc == 0:
                if pid == "vault":
                    _clear_hanoi_caches()
                set_feedback("system", True, t("cc_system.vault_fb_creds_ok"))
                if callable(on_mounted_cb):
                    on_mounted_cb()
            else:
                set_feedback("system", False, t("cc_system.vault_fb_err", p0=(out.splitlines()[-1] if out else "auth failed")[:140]))

        run_helper_async(
            cc_panel,
            "vault_busy",
            "AUTH",
            "nc-vault",
            "vault_mount",
            ["profile-op-stdin"],
            stdin_data=f"op=creds\nprofile={pid}\nsmb_user={smb_u}\nsmb_pass={smb_p}\npersist=1\n",
            timeout=25.0,
            on_done=_on_creds,
        )
        return True

    if action_id == "cc_sys_vault_share_add" or action_id.startswith("cc_sys_vault_share_add|"):
        pid = action_id.split("|", 1)[1] if "|" in action_id else _get_active_profile_id()
        spec = str(text or "").strip()
        if not spec or ".." in spec or not re.match(r"^[a-zA-Z0-9_.:/{}$-]{1,128}$", spec):
            set_feedback("system", False, t("cc_system.vault_fb_err", p0=spec or "empty"))
            return True
        cfg = load_resilience_config()
        vcfg = cfg["vault"] if pid == "vault" else (cfg.get("nas") or {}).get(pid.split(".", 1)[1], {})
        shares = list(vcfg.get("shares") or [])
        if spec not in shares:
            shares.append(spec)
        if save_shares_list(cc_panel, shares, ok_msg=t("cc_system.vault_fb_share_added", p0=spec), profile_id=pid):
            STATE.set("system", "vault_sel_share_idx", len(shares) - 1)
        return True
    return False

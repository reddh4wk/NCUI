#!/usr/bin/env python3
"""NC-UI Bootloader Compatibility Pack — systemd-boot Studio (`nc-boot-systemd`)."""

from __future__ import annotations

import glob
import json
import os
import re

from core import probe
from core.bootloaders.base import BootloaderBackend, esp_candidates, open_boot_config_in_editor, parse_bool_yesno, run_boot_helper_async
from core.i18n import t
from core.state import STATE
from ui.canvas import Canvas
from ui.kit import ActionBtn, Badge, Box, InlineField, InspectorCell, SelectPill, StateBadge, Txt, set_feedback, start_inline_input


def find_sdboot_esp() -> str:
    for esp in esp_candidates():
        if os.path.isfile(os.path.join(esp, "loader", "loader.conf")) or os.path.isdir(os.path.join(esp, "loader")):
            return esp
    return esp_candidates()[0]


def parse_loader_conf(raw: str) -> dict:
    model = {
        "default": "",
        "timeout": "5",
        "console_mode": "keep",
        "editor": True,
        "auto_entries": True,
        "auto_firmware": True,
        "beep": False,
        "extra": [],
    }
    for ln in (raw or "").splitlines():
        s = ln.strip()
        if not s or s.startswith("#"):
            continue
        parts = s.split(None, 1)
        if len(parts) != 2:
            continue
        k, v = parts[0].lower(), parts[1].strip()
        if k == "default":
            model["default"] = v
        elif k == "timeout":
            model["timeout"] = v
        elif k == "console-mode":
            model["console_mode"] = v
        elif k == "editor":
            model["editor"] = parse_bool_yesno(v, True)
        elif k == "auto-entries":
            model["auto_entries"] = parse_bool_yesno(v, True)
        elif k == "auto-firmware":
            model["auto_firmware"] = parse_bool_yesno(v, True)
        elif k == "beep":
            model["beep"] = parse_bool_yesno(v, False)
        else:
            model["extra"].append((k, v))
    return model


def render_loader_conf(model: dict) -> str:
    lines = ["# Managed by NC-UI Bootloader Studio"]
    if str(model.get("default") or "").strip():
        lines.append(f"default {model['default'].strip()}")
    lines.append(f"timeout {model.get('timeout', '5')}")
    lines.append(f"console-mode {model.get('console_mode', 'keep')}")
    lines.append(f"editor {'yes' if model.get('editor', True) else 'no'}")
    lines.append(f"auto-entries {'yes' if model.get('auto_entries', True) else 'no'}")
    lines.append(f"auto-firmware {'yes' if model.get('auto_firmware', True) else 'no'}")
    if model.get("beep"):
        lines.append("beep yes")
    for k, v in model.get("extra") or []:
        lines.append(f"{k} {v}")
    lines.append("")
    return "\n".join(lines)


def _parse_entry_file(path: str) -> dict:
    eid = os.path.basename(path)
    ent = {
        "id": eid,
        "type": "type1",
        "title": eid,
        "version": "-",
        "target": "-",
        "linux": "",
        "efi": "",
        "initrd": [],
        "options": "",
        "is_default": False,
        "is_selected": False,
        "editable": True,
        "extra": [],
    }
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            for ln in f:
                s = ln.strip()
                if not s or s.startswith("#"):
                    continue
                parts = s.split(None, 1)
                if len(parts) != 2:
                    continue
                k, v = parts[0].lower(), parts[1].strip()
                if k == "title":
                    ent["title"] = v
                elif k == "version":
                    ent["version"] = v
                elif k == "linux":
                    ent["linux"] = v
                    ent["target"] = v
                elif k == "efi":
                    ent["efi"] = v
                    ent["target"] = v
                elif k == "initrd":
                    ent["initrd"].append(v)
                elif k == "options":
                    ent["options"] = (ent["options"] + " " + v).strip() if ent["options"] else v
                else:
                    ent["extra"].append((k, v))
    except OSError:
        pass
    return ent


def render_entry_conf(ent: dict) -> str:
    lines = [f"title {ent.get('title') or ent.get('id', 'Linux')}"]
    if ent.get("version") and ent["version"] != "-":
        lines.append(f"version {ent['version']}")
    if ent.get("linux"):
        lines.append(f"linux {ent['linux']}")
    elif ent.get("efi"):
        lines.append(f"efi {ent['efi']}")
    for rd in ent.get("initrd") or []:
        if rd:
            lines.append(f"initrd {rd}")
    if str(ent.get("options") or "").strip():
        lines.append(f"options {ent['options'].strip()}")
    for k, v in ent.get("extra") or []:
        lines.append(f"{k} {v}")
    lines.append("")
    return "\n".join(lines)


def _discover_entries(esp: str, model: dict) -> list[dict]:
    file_entries: dict[str, dict] = {}
    for ep in sorted(glob.glob(os.path.join(esp, "loader", "entries", "*.conf"))):
        ent = _parse_entry_file(ep)
        file_entries[ent["id"]] = ent

    entries: list[dict] = []
    seen: set[str] = set()
    if probe.has_bin("bootctl"):
        ok, raw = probe.run_cmd(["bootctl", "list", "--json=short"], timeout=2.0)
        if ok and raw.strip().startswith("["):
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, list):
                    for item in parsed:
                        eid = str(item.get("id") or "")
                        if not eid:
                            continue
                        seen.add(eid)
                        fe = dict(file_entries.get(eid) or {})
                        etype = str(item.get("type") or fe.get("type") or "type1")
                        target = fe.get("target") or item.get("linux") or item.get("efi") or "-"
                        entries.append({
                            "id": eid,
                            "type": etype,
                            "title": str(item.get("showTitle") or item.get("title") or fe.get("title") or eid),
                            "version": str(item.get("version") or fe.get("version") or ("UKI" if etype == "type2" else "-")),
                            "target": str(target),
                            "linux": str(fe.get("linux") or item.get("linux") or ""),
                            "efi": str(fe.get("efi") or item.get("efi") or ""),
                            "initrd": list(fe.get("initrd") or item.get("initrd") or []),
                            "options": str(fe.get("options") or item.get("options") or ""),
                            "is_default": bool(item.get("isDefault")),
                            "is_selected": bool(item.get("isSelected")),
                            "editable": bool(eid.endswith(".conf") and eid in file_entries),
                            "extra": list(fe.get("extra") or []),
                        })
            except Exception:
                pass

    for eid, fe in file_entries.items():
        if eid not in seen:
            fe["is_default"] = (model.get("default") == eid)
            entries.append(fe)
            seen.add(eid)

    for uki in sorted(glob.glob(os.path.join(esp, "EFI", "Linux", "*.efi"))):
        ub = os.path.basename(uki)
        if ub not in seen:
            entries.append({
                "id": ub,
                "type": "type2",
                "title": ub,
                "version": "UKI",
                "target": uki,
                "linux": "",
                "efi": uki,
                "initrd": [],
                "options": "",
                "is_default": (model.get("default") == ub),
                "is_selected": False,
                "editable": False,
                "extra": [],
            })
    return entries


def load_sdboot_studio_data() -> dict:
    esp = find_sdboot_esp()
    conf_path = os.path.join(esp, "loader", "loader.conf")
    raw = ""
    readable = False
    if os.path.isfile(conf_path):
        try:
            raw = open(conf_path, "r", encoding="utf-8", errors="ignore").read()
            readable = True
        except OSError:
            pass
    live = parse_loader_conf(raw)
    draft = STATE.get("telemetry", "sdboot_draft", None)
    is_dirty = isinstance(draft, dict)
    model = json.loads(json.dumps(draft)) if is_dirty else live
    entries = _discover_entries(esp, model)

    sel_id = str(STATE.get("telemetry", "sdboot_selected_id", "") or "")
    if not sel_id or not any(e["id"] == sel_id for e in entries):
        sel_id = entries[0]["id"] if entries else ""

    return {
        "esp": esp,
        "conf_path": conf_path,
        "readable": readable,
        "is_dirty": is_dirty,
        "model": model,
        "entries": entries,
        "selected_id": sel_id,
        "has_bootctl": probe.has_bin("bootctl"),
        "rescue_busy": str(STATE.get("system", "rescue_busy", "") or ""),
    }


def _stage_sdboot_draft(mutator) -> None:
    st = load_sdboot_studio_data()
    draft = json.loads(json.dumps(st["model"]))
    mutator(draft)
    STATE.set("telemetry", "sdboot_draft", draft)


class SystemdBootBackend(BootloaderBackend):
    """systemd-boot manager backend (`nc-boot-systemd`)."""

    kind = "systemd"

    def build_cards(self, cc_panel, canvas: Canvas, bl_info: dict) -> list:
        st = load_sdboot_studio_data()
        m = st["model"]
        is_dirty = st["is_dirty"]
        cards = []

        acts1 = [StateBadge(st["readable"], t("cc_system.boot_live_badge"))]
        if st["rescue_busy"]:
            acts1.append(Badge(t("cc_system.rescue_busy_badge", p0=st["rescue_busy"]), style="warn"))
        if is_dirty:
            acts1.append(Badge(t("cc_system.boot_preview_badge"), style="warn"))
        if st["has_bootctl"]:
            acts1.append(ActionBtn(t("cc_system.boot_status_btn"), "cc_boot:bootctl_status", tone="neutral"))
            acts1.append(ActionBtn(t("cc_system.sdboot_update_btn"), "cc_boot:sdboot_update", tone="neutral"))
        acts1.append(ActionBtn(t("cc_system.boot_reset_btn"), "cc_boot:sdboot_reset", tone="warn" if is_dirty else "muted"))
        acts1.append(ActionBtn(t("cc_system.boot_apply_btn"), "cc_boot:sdboot_apply", tone="apply" if is_dirty else "muted"))

        box1 = Box(t("cc_system.boot_sdboot_title"), icon="\uf120", actions=acts1, highlighted=False)
        box1.add_row(" ")

        cur_to = str(m.get("timeout", "5"))
        to_pills = " ".join(
            SelectPill(lbl, f"cc_boot:sdboot_to:{val}", selected=(cur_to == val), dirty=(is_dirty and cur_to == val))
            for val, lbl in (("0", "0s"), ("3", "3s"), ("5", "5s"), ("10", "10s"), ("menu-force", t("cc_system.sdboot_to_force")), ("menu-hidden", t("cc_system.sdboot_to_hidden")))
        )
        box1.add_kv(
            t("cc_settings.boot_timeout"),
            to_pills,
            right_markup=f"{Txt(st['conf_path'], role='schema')} {ActionBtn(t('cc_system.open_in_editor'), 'cc_boot:open_editor', tone='neutral')}",
        )

        cur_cm = str(m.get("console_mode", "keep"))
        cm_pills = " ".join(
            SelectPill(cm, f"cc_boot:sdboot_cm:{cm}", selected=(cur_cm == cm))
            for cm in ("auto", "max", "keep", "0", "1", "2")
        )
        box1.add_kv(t("cc_system.sdboot_console_mode"), cm_pills)

        flags_pills = " ".join([
            SelectPill(t("cc_system.sdboot_editor"), "cc_boot:sdboot_tog:editor", selected=bool(m.get("editor", True))),
            SelectPill(t("cc_system.sdboot_auto_entries"), "cc_boot:sdboot_tog:auto_entries", selected=bool(m.get("auto_entries", True))),
            SelectPill(t("cc_system.sdboot_auto_fw"), "cc_boot:sdboot_tog:auto_firmware", selected=bool(m.get("auto_firmware", True))),
            SelectPill(t("cc_system.sdboot_beep"), "cc_boot:sdboot_tog:beep", selected=bool(m.get("beep", False))),
        ])
        box1.add_kv(t("cc_system.boot_timeout_flags"), flags_pills)
        box1.add_row(" ")
        cards.append(box1)

        entries = st["entries"]
        box2 = Box(
            t("cc_system.boot_entries_box", p0=len(entries)),
            icon="\uf03a",
            actions=[ActionBtn(t("cc_system.boot_add_btn"), "cc_boot:sdboot_add", tone="apply")],
            highlighted=False,
        )
        sel_id = st["selected_id"]
        rows = []
        for idx, ent in enumerate(entries):
            eid = ent["id"]
            is_sel = (eid == sel_id)
            cell = InspectorCell(canvas.truncate_plain(ent["title"], 30), f"cc_boot:sdboot_sel:{idx}", selected=is_sel)
            acts = [
                SelectPill(t("cc_system.boot_default_lbl"), f"cc_boot:sdboot_def:{idx}", selected=bool(ent["is_default"])),
                ActionBtn(t("cc_system.boot_next_btn"), f"cc_boot:sdboot_once:{idx}", tone="neutral"),
            ]
            if ent["editable"] and len(entries) > 1:
                acts.append(ActionBtn("x", f"cc_boot:sdboot_del:{idx}", tone="danger_soft", min_chars=1))
            rows.append([cell, Txt(canvas.truncate_plain(ent["version"], 16), role="val"), " ".join(acts)])

        if rows:
            box2.add_table(
                headers=[t("cc_system.boot_col_entry"), t("cc_system.boot_col_ver"), t("cc_system.col_actions")],
                widths=[30, 16, 26],
                rows=rows,
                aligns=["left", "left", "right"],
            )
        else:
            box2.add_row(f"  {Txt(t('cc_system.boot_no_entries'), role='inactive')}")

        sel_ent = next((e for e in entries if e["id"] == sel_id), None)
        if sel_ent is not None:
            box2.add_section(t("cc_system.boot_entry_insp"))
            if sel_ent["editable"]:
                box2.add_kv(
                    t("cc_system.boot_fld_title"),
                    InlineField(f"sd_ttl_{sel_ent['id']}", f"cc_boot:sdboot_edit:title:{entries.index(sel_ent)}", value=sel_ent["title"], width=36),
                    right_markup=Txt(sel_ent["id"], role="schema"),
                )
                box2.add_kv(
                    t("cc_system.boot_fld_path"),
                    InlineField(f"sd_tgt_{sel_ent['id']}", f"cc_boot:sdboot_edit:target:{entries.index(sel_ent)}", value=sel_ent["target"], width=36),
                )
                box2.add_kv(
                    t("cc_system.boot_fld_cmdline"),
                    InlineField(
                        f"sd_opt_{sel_ent['id']}",
                        f"cc_boot:sdboot_edit:options:{entries.index(sel_ent)}",
                        value=sel_ent["options"],
                        placeholder=t("cc_system.boot_ph_optional"),
                        empty_label=t("cc_system.boot_ph_optional"),
                        width=42,
                    ),
                )
            else:
                box2.add_kv(t("cc_system.boot_fld_title"), Txt(sel_ent["title"], role="focus"), right_markup=Txt(sel_ent["type"].upper(), role="schema"))
                box2.add_kv(t("cc_system.boot_fld_path"), Txt(sel_ent["target"], role="val"))
                if sel_ent["options"]:
                    box2.add_kv(t("cc_system.boot_fld_cmdline"), Txt(canvas.truncate_plain(sel_ent["options"], 60), role="val"))

        cards.append(box2)
        return cards

    def handle_link(self, cc_panel, uri: str) -> bool:
        if not uri.startswith("cc_boot:sdboot_"):
            return False
        sub = uri[len("cc_boot:"):]

        if sub == "sdboot_reset":
            STATE.set("telemetry", "sdboot_draft", None)
            set_feedback("system", True, t("cc_system.limine_fb_reset"))
        elif sub == "sdboot_apply":
            draft = STATE.get("telemetry", "sdboot_draft", None)
            if not isinstance(draft, dict):
                set_feedback("system", True, t("cc_system.limine_fb_no_changes"))
            else:
                payload = render_loader_conf(draft)

                def _on_apply(opened: bool, rc: int, out: str):
                    if opened:
                        return
                    if rc == 0:
                        STATE.set("telemetry", "sdboot_draft", None)
                        set_feedback("system", True, t("cc_system.limine_fb_applied"))
                    else:
                        set_feedback("system", False, t("cc_system.boot_fb_err", p0=(out.splitlines()[-1] if out else "error")[:140]))

                run_boot_helper_async(cc_panel, "SDBOOT", ["sdboot-apply-stdin"], stdin_data=payload, timeout=20.0, on_done=_on_apply)
        elif sub == "sdboot_update":
            def _on_upd(opened: bool, rc: int, out: str):
                if opened:
                    return
                if rc == 0:
                    set_feedback("system", True, t("cc_system.sdboot_fb_updated"))
                else:
                    set_feedback("system", False, t("cc_system.boot_fb_err", p0=(out.splitlines()[-1] if out else "error")[:140]))

            run_boot_helper_async(cc_panel, "SDBOOT", ["sdboot-action-stdin"], stdin_data="update\n", timeout=25.0, on_done=_on_upd)
            return True
        elif sub.startswith("sdboot_to:"):
            v = sub.split(":", 1)[1]
            if v in ("0", "3", "5", "10", "menu-force", "menu-hidden"):
                _stage_sdboot_draft(lambda d, val=v: d.__setitem__("timeout", val))
        elif sub.startswith("sdboot_cm:"):
            v = sub.split(":", 1)[1]
            if v in ("auto", "max", "keep", "0", "1", "2"):
                _stage_sdboot_draft(lambda d, val=v: d.__setitem__("console_mode", val))
        elif sub.startswith("sdboot_tog:"):
            k = sub.split(":", 1)[1]
            if k in ("editor", "auto_entries", "auto_firmware", "beep"):
                _stage_sdboot_draft(lambda d, key=k: d.__setitem__(key, not bool(d.get(key))))
        elif sub.startswith("sdboot_sel:"):
            arg = sub.split(":", 1)[1]
            if arg.isdigit():
                ents = load_sdboot_studio_data()["entries"]
                idx = int(arg)
                if 0 <= idx < len(ents):
                    STATE.set("telemetry", "sdboot_selected_id", ents[idx]["id"])
        elif sub.startswith("sdboot_def:") or sub.startswith("sdboot_once:"):
            op, arg = sub.split(":", 1)
            if arg.isdigit():
                ents = load_sdboot_studio_data()["entries"]
                idx = int(arg)
                if 0 <= idx < len(ents):
                    eid = ents[idx]["id"]
                    act_n = "set-default" if op == "sdboot_def" else "set-oneshot"
                    fb_k = "cc_system.boot_fb_default" if op == "sdboot_def" else "cc_system.boot_fb_oneshot"

                    def _on_act(opened: bool, rc: int, out: str, lbl=eid, k=fb_k):
                        if opened:
                            return
                        if rc == 0:
                            set_feedback("system", True, t(k, p0=lbl))
                        else:
                            set_feedback("system", False, t("cc_system.boot_fb_err", p0=(out.splitlines()[-1] if out else "error")[:140]))

                    run_boot_helper_async(cc_panel, "SDBOOT", ["sdboot-action-stdin"], stdin_data=f"{act_n}:{eid}\n", timeout=15.0, on_done=_on_act)
                    return True
        elif sub.startswith("sdboot_del:"):
            arg = sub.split(":", 1)[1]
            if arg.isdigit():
                ents = load_sdboot_studio_data()["entries"]
                idx = int(arg)
                if 0 <= idx < len(ents) and ents[idx]["editable"]:
                    eid = ents[idx]["id"]

                    def _on_del(opened: bool, rc: int, out: str, lbl=eid):
                        if opened:
                            return
                        if rc == 0:
                            set_feedback("system", True, t("cc_system.sdboot_fb_deleted", p0=lbl))
                        else:
                            set_feedback("system", False, t("cc_system.boot_fb_err", p0=(out.splitlines()[-1] if out else "error")[:140]))

                    run_boot_helper_async(cc_panel, "SDBOOT", ["sdboot-del-entry-stdin"], stdin_data=f"{eid}\n", timeout=15.0, on_done=_on_del)
                    return True
        elif sub.startswith("sdboot_edit:"):
            _, fld, arg = sub.split(":", 2)
            if arg.isdigit() and fld in ("title", "target", "options"):
                ents = load_sdboot_studio_data()["entries"]
                idx = int(arg)
                if 0 <= idx < len(ents) and ents[idx]["editable"]:
                    ent = ents[idx]
                    init_v = str(ent.get(fld) or "")

                    def _commit(raw_s: str, e=dict(ent), f=fld):
                        if f == "title":
                            e["title"] = raw_s.strip()
                        elif f == "target":
                            val = raw_s.strip()
                            if val.lower().endswith(".efi"):
                                e["efi"] = val
                                e["linux"] = ""
                            else:
                                e["linux"] = val
                                e["efi"] = ""
                        else:
                            e["options"] = raw_s.strip()
                        payload = f"{e['id']}\n{render_entry_conf(e)}"
                        run_boot_helper_async(
                            cc_panel,
                            "SDBOOT",
                            ["sdboot-entry-stdin"],
                            stdin_data=payload,
                            timeout=15.0,
                            on_done=lambda op, rc, out: (not op) and set_feedback("system", rc == 0, t("cc_system.limine_fb_applied") if rc == 0 else t("cc_system.boot_fb_err", p0=out[:120])),
                        )

                    start_inline_input(
                        f"sd_fld_{fld}_{ent['id']}",
                        shell=cc_panel.shell,
                        trigger_uri=uri,
                        initial_text=init_v,
                        max_len=240,
                        strip_leading_hash=False,
                        uppercase=False,
                        validator=(lambda s: bool(s.strip())) if fld in ("title", "target") else (lambda _s: True),
                        on_commit=_commit,
                    )
                    return True
        elif sub == "sdboot_add":
            cc_panel.request_prompt("cc_boot_sd_add_title", t("cc_system.boot_prompt_add_lbl"), "", title=t("cc_system.sdboot_prompt_add_title"), required=True)
            return True
        else:
            return False

        if cc_panel and cc_panel.shell:
            cc_panel.shell.refresh_view()
        return True

    def handle_prompt(self, cc_panel, action_id: str, text: str) -> bool:
        if action_id == "cc_boot_sd_add_title":
            ttl = str(text or "").strip()
            if not ttl:
                return True
            cc_panel.request_prompt(
                f"cc_boot_sd_add_path|{ttl}",
                t("cc_system.sdboot_prompt_path_lbl", p0=ttl),
                "/vmlinuz-linux",
                title=t("cc_system.sdboot_prompt_add_title"),
                required=True,
            )
            return True
        if action_id.startswith("cc_boot_sd_add_path|"):
            ttl = action_id.split("|", 1)[1].strip()
            path_s = str(text or "").strip()
            if not ttl or not path_s:
                return True
            slug = re.sub(r"[^a-zA-Z0-9_-]+", "-", ttl.lower()).strip("-") or "custom"
            fname = f"ncui-{slug[:36]}.conf"
            ent = {"id": fname, "title": ttl, "linux": "" if path_s.lower().endswith(".efi") else path_s, "efi": path_s if path_s.lower().endswith(".efi") else "", "initrd": [], "options": ""}
            payload = f"{fname}\n{render_entry_conf(ent)}"

            def _on_add(opened: bool, rc: int, out: str, lbl=ttl):
                if opened:
                    return
                if rc == 0:
                    STATE.set("telemetry", "sdboot_selected_id", fname)
                    set_feedback("system", True, t("cc_system.sdboot_fb_added", p0=lbl))
                else:
                    set_feedback("system", False, t("cc_system.boot_fb_err", p0=(out.splitlines()[-1] if out else "error")[:140]))

            run_boot_helper_async(cc_panel, "SDBOOT", ["sdboot-entry-stdin"], stdin_data=payload, timeout=15.0, on_done=_on_add)
            return True
        return False

//! GTK4 + `gtk4-layer-shell` multi-monitor bar windows, modules, keyboard nav,
//! PUA Nerd-Font icon scaling, Cairo `DiskSyncBarModule`, and offscreen `--dump-shot`.

use crate::collectors::{DiskSyncState, ModuleSpec, PillData, StateStore};
use crate::compositor::{focus_workspace, step_workspace, CompositorSnapshot, WorkspaceInfo};
use crate::config::{
    collect_module_list, density_class_for_monitor, effective_bar_height, effective_outer_margin,
    format_custom_text, widget_css_name, BarStyle,
};
use crate::ffi::*;
use libc::{c_char, c_double, c_int, c_uint, c_void};
use nc_common::color::hex_to_rgba_f;
use nc_common::paths::{home_dir, ui_popup_marker_path, ui_socket_path};
use nc_common::sys::find_in_path;
use serde_json::Value;
use std::cell::RefCell;
use std::collections::{HashMap, HashSet};
use std::f64::consts::TAU;
use std::ffi::{CStr, CString};
use std::hash::{Hash, Hasher};
use std::io::Write;
use std::os::unix::net::UnixStream;
use std::os::unix::process::CommandExt;
use std::process::{Command, Stdio};
use std::ptr;
use std::rc::Rc;
use std::sync::{Arc, Mutex, OnceLock};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

const GTK_ALIGN_FILL: c_int = 0;
const GTK_ALIGN_START: c_int = 1;
const GTK_ALIGN_END: c_int = 2;
const GTK_ALIGN_CENTER: c_int = 3;
const DENSITY_CLASSES: [&str; 4] = ["bar-tight", "bar-compact", "bar-uhd", "bar-uhd-hi"];

pub fn cstr(s: &str) -> CString {
    if s.as_bytes().contains(&0) {
        let clean: Vec<u8> = s.bytes().filter(|&b| b != 0).collect();
        CString::new(clean).unwrap_or_else(|_| CString::new("").unwrap())
    } else {
        CString::new(s).unwrap()
    }
}

extern "C" fn drop_box<T>(ptr: *mut c_void) {
    if !ptr.is_null() {
        unsafe {
            drop(Box::from_raw(ptr as *mut T));
        }
    }
}

unsafe fn add_css(w: *mut c_void, cls: &str) {
    if !cls.is_empty() {
        let c = cstr(cls);
        gtk_widget_add_css_class(w, c.as_ptr());
    }
}

unsafe fn rem_css(w: *mut c_void, cls: &str) {
    if !cls.is_empty() {
        let c = cstr(cls);
        gtk_widget_remove_css_class(w, c.as_ptr());
    }
}

unsafe fn connect_sig<T>(obj: *mut c_void, sig: &str, handler: GCallback, data: T) {
    let cs = cstr(sig);
    let raw = Box::into_raw(Box::new(data)) as *mut c_void;
    g_signal_connect_data(obj, cs.as_ptr(), handler, raw, Some(drop_box::<T>), 0);
}

fn is_pua_char(c: char) -> bool {
    let cp = c as u32;
    (0xE000..=0xF8FF).contains(&cp) || (0xF0000..=0x10FFFF).contains(&cp)
}

fn is_standalone_symbol(c: char) -> bool {
    let cp = c as u32;
    is_pua_char(c)
        || (0x2300..=0x23FF).contains(&cp)
        || (0x25A0..=0x27BF).contains(&cp)
        || (0x2B00..=0x2BFF).contains(&cp)
}

fn style_font_sig(style: &BarStyle) -> u64 {
    let mut h = std::collections::hash_map::DefaultHasher::new();
    style.font_sync_ui.hash(&mut h);
    style.font_family.hash(&mut h);
    style.font_size_px.hash(&mut h);
    style.icon_size_pct.hash(&mut h);
    h.finish()
}

thread_local! {
    static CAP_MID_CACHE: RefCell<HashMap<String, i32>> = RefCell::new(HashMap::new());
    static GLYPH_MID_CACHE: RefCell<HashMap<(String, u32, i32), Option<i32>>> = RefCell::new(HashMap::new());
}

unsafe fn pango_ctx_font_key(ctx: *mut c_void) -> String {
    let desc = pango_context_get_font_description(ctx);
    if desc.is_null() {
        return String::new();
    }
    let raw = pango_font_description_to_string(desc);
    if raw.is_null() {
        return String::new();
    }
    let s = CStr::from_ptr(raw).to_string_lossy().into_owned();
    g_free(raw as *mut c_void);
    s
}

/// Cap-height optical center above baseline in Pango units (positive = above baseline).
unsafe fn cached_cap_above_base(ctx: *mut c_void, font_key: &str) -> i32 {
    if let Some(v) = CAP_MID_CACHE.with(|c| c.borrow().get(font_key).copied()) {
        return v;
    }
    let lay = pango_layout_new(ctx);
    pango_layout_set_text(lay, c"H0".as_ptr(), -1);
    let mut ink = PangoRectangle::default();
    let mut log = PangoRectangle::default();
    pango_layout_get_extents(lay, &mut ink, &mut log);
    let base = pango_layout_get_baseline(lay);
    g_object_unref(lay);
    let val = if ink.height > 0 {
        base - (ink.y + ink.height / 2)
    } else {
        base / 2
    };
    CAP_MID_CACHE.with(|c| {
        let mut m = c.borrow_mut();
        if m.len() > 64 {
            m.clear();
        }
        m.insert(font_key.to_string(), val);
    });
    val
}

/// Ink vertical center above baseline in Pango units for a single icon/symbol glyph.
unsafe fn cached_glyph_above_base(
    ctx: *mut c_void,
    font_key: &str,
    ch: char,
    scale: f64,
    normal_weight: bool,
) -> Option<i32> {
    let scale_milli = (scale * 1000.0).round() as i32;
    let cache_key = (font_key.to_string(), ch as u32, if normal_weight { scale_milli } else { -scale_milli });
    if let Some(v) = GLYPH_MID_CACHE.with(|c| c.borrow().get(&cache_key).copied()) {
        return v;
    }
    let lay = pango_layout_new(ctx);
    let mut buf = [0u8; 4];
    let s = ch.encode_utf8(&mut buf);
    let cs = cstr(s);
    pango_layout_set_text(lay, cs.as_ptr(), s.len() as c_int);
    let attrs = pango_attr_list_new();
    if normal_weight {
        let wa = pango_attr_weight_new(PANGO_WEIGHT_NORMAL);
        if !wa.is_null() {
            (*wa).start_index = 0;
            (*wa).end_index = u32::MAX;
            pango_attr_list_insert(attrs, wa);
        }
    }
    if (scale - 1.0).abs() > 0.01 {
        let sa = pango_attr_scale_new(scale);
        if !sa.is_null() {
            (*sa).start_index = 0;
            (*sa).end_index = u32::MAX;
            pango_attr_list_insert(attrs, sa);
        }
    }
    pango_layout_set_attributes(lay, attrs);
    pango_attr_list_unref(attrs);
    let mut ink = PangoRectangle::default();
    let mut log = PangoRectangle::default();
    pango_layout_get_extents(lay, &mut ink, &mut log);
    let base = pango_layout_get_baseline(lay);
    g_object_unref(lay);
    let val = (ink.height > 0).then(|| base - (ink.y + ink.height / 2));
    GLYPH_MID_CACHE.with(|c| {
        let mut m = c.borrow_mut();
        if m.len() > 512 {
            m.clear();
        }
        m.insert(cache_key, val);
    });
    val
}

fn snap_pango_px(delta: i32) -> i32 {
    let px = (delta as f64 / PANGO_SCALE).round().clamp(-6.0, 6.0) as i32;
    px * 1024
}

unsafe fn insert_span_attr(attrs: *mut c_void, attr: *mut PangoAttribute, st: usize, en: usize, replace: bool) {
    if !attr.is_null() {
        (*attr).start_index = st as u32;
        (*attr).end_index = en as u32;
        if replace {
            pango_attr_list_change(attrs, attr);
        } else {
            pango_attr_list_insert(attrs, attr);
        }
    }
}

unsafe fn apply_label_yalign(label: *mut c_void, plain: &str, cap_above: i32, has_alnum: bool) {
    let alloc_h = gtk_widget_get_height(label) as f64;
    if alloc_h <= 2.0 || plain.trim().is_empty() {
        gtk_label_set_yalign(label, 0.5);
        return;
    }
    let lay = gtk_label_get_layout(label);
    if lay.is_null() {
        gtk_label_set_yalign(label, 0.5);
        return;
    }
    let mut ink = PangoRectangle::default();
    let mut log = PangoRectangle::default();
    pango_layout_get_extents(lay, &mut ink, &mut log);
    let base = pango_layout_get_baseline(lay);
    let log_h = log.height as f64 / PANGO_SCALE;
    if log_h <= 0.0 {
        gtk_label_set_yalign(label, 0.5);
        return;
    }
    let optical_mid = if has_alnum {
        (base - cap_above - log.y) as f64 / PANGO_SCALE
    } else if ink.height > 0 {
        (ink.y as f64 + ink.height as f64 * 0.5 - log.y as f64) / PANGO_SCALE
    } else {
        log_h * 0.5
    };
    // Approximate symmetric CSS vertical padding from allocated pill height (`v_pad` in config.rs).
    let v_pad = ((alloc_h - 18.0) / 5.0).clamp(0.0, 6.0).floor();
    let inner_h = (alloc_h - 2.0 * v_pad).max(log_h);
    let slack = inner_h - log_h;
    let yalign = if slack > 0.5 {
        (0.5 + (log_h * 0.5 - optical_mid) / slack).clamp(0.0, 1.0)
    } else {
        0.5
    };
    gtk_label_set_yalign(label, yalign as f32);
}

unsafe fn set_label_scaled(label: *mut c_void, raw: &str, parse_markup: bool, icon_scale: f64) {
    let mut attrs: *mut c_void = ptr::null_mut();
    let mut plain_ptr: *mut c_char = ptr::null_mut();
    let plain_owned: String;
    if parse_markup && raw.contains('<') {
        let cr = cstr(raw);
        let ok = pango_parse_markup(
            cr.as_ptr(),
            -1,
            0,
            &mut attrs,
            &mut plain_ptr,
            ptr::null_mut(),
            ptr::null_mut(),
        );
        if ok != 0 && !plain_ptr.is_null() {
            plain_owned = CStr::from_ptr(plain_ptr).to_string_lossy().into_owned();
            g_free(plain_ptr as *mut c_void);
        } else {
            if !attrs.is_null() {
                pango_attr_list_unref(attrs);
                attrs = ptr::null_mut();
            }
            if !plain_ptr.is_null() {
                g_free(plain_ptr as *mut c_void);
            }
            plain_owned = raw.to_string();
        }
    } else {
        plain_owned = raw.to_string();
    }

    if attrs.is_null() {
        attrs = pango_attr_list_new();
    }
    let feat = pango_attr_font_features_new(c"liga=0, clig=0, dlig=0, hlig=0".as_ptr());
    insert_span_attr(attrs, feat, 0, u32::MAX as usize, false);

    // Apply normal weight (avoids FreeType synthetic emboldening distortion) and optional scale to PUA icons.
    let scale_icons = (icon_scale - 1.0).abs() > 0.01;
    let mut run_start: Option<usize> = None;
    for (bi, ch) in plain_owned.char_indices() {
        if is_pua_char(ch) {
            if run_start.is_none() {
                run_start = Some(bi);
            }
        } else if let Some(st) = run_start.take() {
            insert_span_attr(attrs, pango_attr_weight_new(PANGO_WEIGHT_NORMAL), st, bi, true);
            if scale_icons {
                insert_span_attr(attrs, pango_attr_scale_new(icon_scale), st, bi, true);
            }
        }
    }
    if let Some(st) = run_start {
        let en = plain_owned.len();
        insert_span_attr(attrs, pango_attr_weight_new(PANGO_WEIGHT_NORMAL), st, en, true);
        if scale_icons {
            insert_span_attr(attrs, pango_attr_scale_new(icon_scale), st, en, true);
        }
    }

    // Align every PUA/symbol glyph to a shared horizontal centerline relative to "H0" cap-height
    // (or to the first icon when a multi-icon pill has no text), then optically center the whole
    // layout inside the pill via `gtk_label_set_yalign`.
    let has_alnum = plain_owned.chars().any(char::is_alphanumeric);
    let mut cap_above: i32 = 0;
    if !plain_owned.trim().is_empty() && !gtk_widget_get_parent(label).is_null() {
        let pango_ctx = gtk_widget_get_pango_context(label);
        if !pango_ctx.is_null() {
            let fkey = pango_ctx_font_key(pango_ctx);
            cap_above = cached_cap_above_base(pango_ctx, &fkey);
            let sym_count = plain_owned.chars().filter(|&c| is_standalone_symbol(c)).count();
            if has_alnum || sym_count > 1 {
                let mut ref_above = if has_alnum { Some(cap_above) } else { None };
                for (bi, ch) in plain_owned.char_indices() {
                    if is_standalone_symbol(ch) {
                        let pua = is_pua_char(ch);
                        let sc = if pua && scale_icons { icon_scale } else { 1.0 };
                        if let Some(g_above) = cached_glyph_above_base(pango_ctx, &fkey, ch, sc, pua) {
                            let target = *ref_above.get_or_insert(g_above);
                            let g_rise = snap_pango_px(target - g_above);
                            if g_rise != 0 {
                                insert_span_attr(attrs, pango_attr_rise_new(g_rise), bi, bi + ch.len_utf8(), true);
                            }
                        }
                    }
                }
            }
        }
    }

    let cp = cstr(&plain_owned);
    gtk_label_set_text(label, cp.as_ptr());
    gtk_label_set_attributes(label, attrs);
    pango_attr_list_unref(attrs);

    if !plain_owned.trim().is_empty() && !gtk_widget_get_parent(label).is_null() {
        apply_label_yalign(label, &plain_owned, cap_above, has_alnum);
    }
}

pub type WakeCb = Rc<dyn Fn(&str)>;
type WsClickTarget = Rc<RefCell<(String, i32, u64, String, bool)>>;

#[derive(Clone, Default)]
pub struct ActionCfg {
    pub on_click: String,
    pub on_click_right: String,
    pub on_click_middle: String,
    pub on_scroll_up: String,
    pub on_scroll_down: String,
    pub exec_on_event: bool,
    pub output_name: String,
    pub waybar_compat: bool,
    pub mod_id: String,
    pub wake_cb: Option<WakeCb>,
}

impl ActionCfg {
    fn from_value(
        mod_id: &str,
        cfg: &Value,
        output_name: &str,
        waybar_compat: bool,
        wake_cb: Rc<dyn Fn(&str)>,
    ) -> Self {
        let gs = |k: &str| cfg.get(k).and_then(Value::as_str).unwrap_or("").trim().to_string();
        Self {
            on_click: gs("on-click"),
            on_click_right: gs("on-click-right"),
            on_click_middle: gs("on-click-middle"),
            on_scroll_up: gs("on-scroll-up"),
            on_scroll_down: gs("on-scroll-down"),
            exec_on_event: cfg.get("exec-on-event").and_then(Value::as_bool).unwrap_or(true),
            output_name: output_name.to_string(),
            waybar_compat,
            mod_id: mod_id.to_string(),
            wake_cb: Some(wake_cb),
        }
    }

    fn is_interactive(&self) -> bool {
        !self.on_click.is_empty()
            || !self.on_click_right.is_empty()
            || !self.on_click_middle.is_empty()
            || !self.on_scroll_up.is_empty()
            || !self.on_scroll_down.is_empty()
    }

    fn has_scroll(&self) -> bool {
        !self.on_scroll_up.is_empty() || !self.on_scroll_down.is_empty()
    }

    fn run(&self, raw: &str, via_kbd: bool) {
        if raw.is_empty() {
            return;
        }
        let mut cmd_str = raw.to_string();
        if via_kbd
            && (cmd_str.starts_with("nc-ctl popup ")
                || cmd_str == "nc-ctl settings"
                || cmd_str.starts_with("nc-ctl settings "))
            && !cmd_str.contains("--kbd")
        {
            cmd_str.push_str(" --kbd");
        }
        if !via_kbd {
            if let Some(tgt) = popup_target_from_cmd(&cmd_str) {
                record_popup_click(&tgt);
            }
        }
        spawn_detached(&cmd_str, &self.output_name, self.waybar_compat);
        if self.exec_on_event {
            if let Some(ref cb) = self.wake_cb {
                cb(&self.mod_id);
            }
        }
    }
}

pub fn spawn_detached(cmd_str: &str, output_name: &str, waybar_compat: bool) {
    let trimmed = cmd_str.trim();
    if trimmed.is_empty() {
        return;
    }
    let has_shell_meta = trimmed.chars().any(|c| {
        matches!(
            c,
            '|' | '&' | ';' | '<' | '>' | '(' | ')' | '$' | '`' | '\\' | '"' | '\'' | '*' | '?' | '~' | '\n'
        )
    });
    let mut cmd = if !has_shell_meta {
        let mut parts = trimmed.split_whitespace();
        let Some(prog) = parts.next() else { return };
        let resolved = find_in_path(prog)
            .map(|p| p.to_string_lossy().into_owned())
            .unwrap_or_else(|| prog.to_string());
        let mut c = Command::new(resolved);
        c.args(parts);
        c
    } else {
        let mut c = Command::new("/bin/sh");
        c.args(["-c", trimmed]);
        c
    };
    cmd.current_dir(home_dir())
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null());
    if !output_name.is_empty() {
        cmd.env("NC_BAR_OUTPUT_NAME", output_name);
        if waybar_compat {
            cmd.env("WAYBAR_OUTPUT_NAME", output_name);
        }
    }
    unsafe {
        cmd.pre_exec(|| {
            libc::setsid();
            Ok(())
        });
    }
    let _ = cmd.spawn();
}

extern "C" fn on_click_pressed(
    gesture: *mut c_void,
    _n_press: c_int,
    _x: c_double,
    _y: c_double,
    data: *mut c_void,
) {
    let act = unsafe { &*(data as *const ActionCfg) };
    let btn = unsafe { gtk_gesture_single_get_current_button(gesture) };
    match btn {
        1 => act.run(&act.on_click, false),
        2 => act.run(&act.on_click_middle, false),
        3 => act.run(&act.on_click_right, false),
        _ => {}
    }
}

static LAST_CLICKED_POPUP: OnceLock<Mutex<Option<(String, Instant, bool)>>> = OnceLock::new();

fn last_clicked_popup() -> &'static Mutex<Option<(String, Instant, bool)>> {
    LAST_CLICKED_POPUP.get_or_init(|| Mutex::new(None))
}

fn popup_target_from_cmd(cmd: &str) -> Option<String> {
    let mut parts = cmd.split_whitespace();
    let prog = parts.next()?;
    if prog != "nc-ctl" && !prog.ends_with("/nc-ctl") {
        return None;
    }
    if parts.next()? != "popup" {
        return None;
    }
    let mut target: Option<&str> = None;
    for tok in parts {
        if tok == "--startup" {
            return None;
        }
        if !tok.starts_with('-') && target.is_none() {
            target = Some(tok);
        }
    }
    target.filter(|s| !s.is_empty()).map(str::to_string)
}

fn record_popup_click(target: &str) {
    if let Ok(mut g) = last_clicked_popup().lock() {
        *g = Some((target.to_string(), Instant::now(), true));
    }
}

fn active_popup_marker() -> Option<String> {
    let mp = ui_popup_marker_path();
    let s = std::fs::read_to_string(mp).ok()?;
    let t = s.trim();
    if t.is_empty() { None } else { Some(t.to_string()) }
}

fn send_popup_hint(payload: &str) {
    let sock = ui_socket_path();
    let Ok(mut stream) = UnixStream::connect(&sock) else { return };
    let _ = stream.set_write_timeout(Some(Duration::from_millis(5)));
    let _ = stream.set_nonblocking(true);
    let _ = stream.write_all(payload.as_bytes());
}

fn send_bar_dismiss(for_panel: &str, delay_ms: u32, force: bool) {
    let body = serde_json::json!({
        "cmd": "bar-dismiss",
        "for_panel": for_panel,
        "delay_ms": delay_ms,
        "force": force,
    });
    send_popup_hint(&format!("{body}\n"));
}

fn send_bar_stay(for_panel: &str) {
    let body = serde_json::json!({
        "cmd": "bar-stay",
        "for_panel": for_panel,
    });
    send_popup_hint(&format!("{body}\n"));
}

/// Dismiss an open anchored popup when compositor workspace or focused window changes.
pub fn notify_popup_compositor_switch() {
    if let Some(open_panel) = active_popup_marker() {
        send_bar_dismiss(&open_panel, 60, true);
    }
}

extern "C" fn on_deferred_popup_leave(data: *mut c_void) -> c_int {
    let target = unsafe { Box::from_raw(data as *mut String) };
    let still_left = last_clicked_popup()
        .lock()
        .ok()
        .and_then(|g| g.as_ref().map(|(t, _, inside)| t == target.as_str() && !*inside))
        .unwrap_or(true);
    if still_left && active_popup_marker().as_deref() == Some(target.as_str()) {
        send_bar_dismiss(&target, 240, false);
    }
    0
}

struct HoverData {
    target: *mut c_void,
    flag: Option<Rc<RefCell<bool>>>,
    popup_target: Option<String>,
}

extern "C" fn on_motion_enter(_ctrl: *mut c_void, _x: c_double, _y: c_double, data: *mut c_void) {
    let hd = unsafe { &*(data as *const HoverData) };
    unsafe {
        add_css(hd.target, "nc-hover");
        if let Some(ref f) = hd.flag {
            *f.borrow_mut() = true;
            gtk_widget_queue_draw(hd.target);
        }
    }
    if let Some(ref pt) = hd.popup_target {
        if let Ok(mut g) = last_clicked_popup().lock() {
            if let Some((ref t, _, ref mut inside)) = *g {
                if t == pt {
                    *inside = true;
                }
            }
        }
    }
    if let Some(open_panel) = active_popup_marker() {
        if hd.popup_target.as_deref() == Some(open_panel.as_str()) {
            send_bar_stay(&open_panel);
        } else {
            send_bar_dismiss(&open_panel, 180, false);
        }
    }
}

extern "C" fn on_motion_leave(_ctrl: *mut c_void, data: *mut c_void) {
    let hd = unsafe { &*(data as *const HoverData) };
    unsafe {
        rem_css(hd.target, "nc-hover");
        if let Some(ref f) = hd.flag {
            *f.borrow_mut() = false;
            gtk_widget_queue_draw(hd.target);
        }
    }
    if let Some(ref pt) = hd.popup_target {
        let mut schedule_deferred = false;
        if let Ok(mut g) = last_clicked_popup().lock() {
            if let Some((ref t, ts, ref mut inside)) = *g {
                if t == pt {
                    *inside = false;
                    if ts.elapsed() < Duration::from_millis(350) {
                        schedule_deferred = true;
                    }
                }
            }
        }
        if let Some(open_panel) = active_popup_marker() {
            if open_panel == *pt {
                send_bar_dismiss(&open_panel, 340, false);
                return;
            }
        }
        if schedule_deferred {
            let raw = Box::into_raw(Box::new(pt.clone())) as *mut c_void;
            unsafe {
                g_timeout_add(140, on_deferred_popup_leave, raw);
            }
        }
    }
}

extern "C" fn on_scroll_ev(
    _ctrl: *mut c_void,
    _dx: c_double,
    dy: c_double,
    data: *mut c_void,
) -> c_int {
    let act = unsafe { &*(data as *const ActionCfg) };
    if dy < 0.0 && !act.on_scroll_up.is_empty() {
        act.run(&act.on_scroll_up, false);
        return 1;
    }
    if dy > 0.0 && !act.on_scroll_down.is_empty() {
        act.run(&act.on_scroll_down, false);
        return 1;
    }
    0
}

unsafe fn attach_pointer_controllers(
    widget: *mut c_void,
    act: &ActionCfg,
    hover_flag: Option<Rc<RefCell<bool>>>,
) {
    if act.is_interactive() {
        gtk_widget_set_cursor_from_name(widget, c"pointer".as_ptr());
        let g = gtk_gesture_click_new();
        gtk_gesture_single_set_button(g, 0);
        connect_sig(
            g,
            "pressed",
            std::mem::transmute::<
                extern "C" fn(*mut c_void, c_int, c_double, c_double, *mut c_void),
                GCallback,
            >(on_click_pressed),
            act.clone(),
        );
        gtk_widget_add_controller(widget, g);

        let popup_target = popup_target_from_cmd(&act.on_click);
        let m = gtk_event_controller_motion_new();
        connect_sig(
            m,
            "enter",
            std::mem::transmute::<
                extern "C" fn(*mut c_void, c_double, c_double, *mut c_void),
                GCallback,
            >(on_motion_enter),
            HoverData {
                target: widget,
                flag: hover_flag.clone(),
                popup_target: popup_target.clone(),
            },
        );
        connect_sig(
            m,
            "leave",
            std::mem::transmute::<extern "C" fn(*mut c_void, *mut c_void), GCallback>(
                on_motion_leave,
            ),
            HoverData {
                target: widget,
                flag: hover_flag,
                popup_target,
            },
        );
        gtk_widget_add_controller(widget, m);
    }
    if act.has_scroll() {
        let sc = gtk_event_controller_scroll_new(
            GTK_EVENT_CONTROLLER_SCROLL_VERTICAL | GTK_EVENT_CONTROLLER_SCROLL_DISCRETE,
        );
        connect_sig(
            sc,
            "scroll",
            std::mem::transmute::<
                extern "C" fn(*mut c_void, c_double, c_double, *mut c_void) -> c_int,
                GCallback,
            >(on_scroll_ev),
            act.clone(),
        );
        gtk_widget_add_controller(widget, sc);
    }
}

fn base_classes_from_cfg(cfg: &Value, default_cls: &str) -> Vec<String> {
    let mut out = Vec::new();
    match cfg.get("class") {
        Some(Value::String(s)) => {
            for tok in s.split_whitespace() {
                out.push(tok.to_string());
            }
        }
        Some(Value::Array(a)) => {
            for v in a {
                if let Some(s) = v.as_str() {
                    let t = s.trim();
                    if !t.is_empty() {
                        out.push(t.to_string());
                    }
                }
            }
        }
        _ => {}
    }
    if out.is_empty() && !default_cls.is_empty() {
        out.push(default_cls.to_string());
    }
    out
}

#[derive(Clone)]
pub enum FocusAction {
    Cmd(ActionCfg),
    WsSlot {
        compositor: String,
        idx: i32,
        id: u64,
        output: String,
    },
    WsSingle {
        compositor: String,
    },
}

#[derive(Clone)]
pub struct FocusItem {
    pub id: String,
    pub widget: *mut c_void,
    pub action: FocusAction,
}

// --- Custom text / static / panel pill module ---
struct CustomTextMod {
    mod_id: String,
    label: *mut c_void,
    format: String,
    format_icons: Option<Value>,
    tooltip_en: bool,
    hide_empty: bool,
    is_static: bool,
    base_classes: Vec<String>,
    dyn_classes: Vec<String>,
    last_markup: String,
    last_font_sig: u64,
    last_tooltip: String,
    last_visible: bool,
    act: ActionCfg,
}

impl CustomTextMod {
    unsafe fn new(
        mod_id: &str,
        cfg: &Value,
        has_poller: bool,
        style: &BarStyle,
        output_name: &str,
        wake_cb: Rc<dyn Fn(&str)>,
    ) -> Self {
        let label = gtk_label_new(c"".as_ptr());
        let cname = cstr(&widget_css_name(mod_id));
        gtk_widget_set_name(label, cname.as_ptr());
        gtk_label_set_single_line_mode(label, 1);
        gtk_label_set_yalign(label, 0.5);
        gtk_widget_set_valign(label, GTK_ALIGN_FILL);
        gtk_widget_set_vexpand(label, 1);
        let max_len = cfg.get("max-length").and_then(Value::as_i64).unwrap_or(0) as i32;
        if max_len > 0 {
            gtk_label_set_max_width_chars(label, max_len);
            gtk_label_set_ellipsize(label, PANGO_ELLIPSIZE_END);
        }
        let default_cls = if mod_id == "custom/media" {
            "module-nc-media"
        } else {
            "module-nc"
        };
        let base_classes = base_classes_from_cfg(cfg, default_cls);
        for c in &base_classes {
            add_css(label, c);
        }
        let act = ActionCfg::from_value(mod_id, cfg, output_name, style.waybar_compat, wake_cb);
        attach_pointer_controllers(label, &act, None);

        let format = cfg
            .get("format")
            .and_then(Value::as_str)
            .unwrap_or("{}")
            .to_string();
        let format_icons = cfg.get("format-icons").cloned();
        let tooltip_en = cfg.get("tooltip").and_then(Value::as_bool).unwrap_or(true);
        let hide_empty = cfg.get("hide-empty-text").and_then(Value::as_bool).unwrap_or(false)
            || mod_id == "custom/media"
            || mod_id == "custom/telegram";
        let is_static = !has_poller;
        let icon_scale = (style.icon_size_pct as f64 / 100.0).clamp(0.7, 1.6);

        let mut m = Self {
            mod_id: mod_id.to_string(),
            label,
            format,
            format_icons,
            tooltip_en,
            hide_empty,
            is_static,
            base_classes,
            dyn_classes: Vec::new(),
            last_markup: String::new(),
            last_font_sig: 0,
            last_tooltip: String::new(),
            last_visible: false,
            act,
        };
        if is_static {
            let txt = format_custom_text(&m.format, "", "", 0, m.format_icons.as_ref());
            if !txt.is_empty() {
                set_label_scaled(label, &txt, true, icon_scale);
                m.last_markup = txt;
                m.last_visible = true;
                gtk_widget_set_visible(label, 1);
            } else {
                gtk_widget_set_visible(label, 0);
            }
            if let Some(tip) = cfg.get("tooltip-format").and_then(Value::as_str) {
                if tooltip_en && !tip.is_empty() {
                    let ct = cstr(tip);
                    gtk_widget_set_tooltip_text(label, ct.as_ptr());
                }
            }
        } else {
            gtk_widget_set_visible(label, 0);
        }
        m
    }

    unsafe fn apply_pill(&mut self, pill: Option<&PillData>, icon_scale: f64, font_sig: u64) {
        let ready = gtk_widget_get_height(self.label) > 2;
        let style_dirty = ready && self.last_font_sig != font_sig;
        if self.is_static {
            if style_dirty && !self.last_markup.is_empty() {
                set_label_scaled(self.label, &self.last_markup, true, icon_scale);
                self.last_font_sig = font_sig;
            }
            return;
        }
        let Some(p) = pill else {
            return;
        };
        let empty_cls = p
            .classes
            .iter()
            .any(|c| c == "module-nc-empty" || c == "module-nc-media-empty" || c == "empty");
        let rendered = format_custom_text(
            &self.format,
            &p.text,
            &p.alt,
            p.percentage,
            self.format_icons.as_ref(),
        );
        let vis = p.visible && !empty_cls && (!self.hide_empty || !rendered.trim().is_empty());
        if !vis {
            if self.last_visible {
                gtk_widget_set_visible(self.label, 0);
                self.last_visible = false;
            }
            return;
        }
        if rendered != self.last_markup || style_dirty {
            set_label_scaled(self.label, &rendered, true, icon_scale);
            self.last_markup = rendered;
            self.last_font_sig = if ready { font_sig } else { 0 };
        }
        let wanted: Vec<String> = p
            .classes
            .iter()
            .filter(|c| !self.base_classes.contains(*c))
            .cloned()
            .collect();
        if wanted != self.dyn_classes {
            for old in &self.dyn_classes {
                if !wanted.contains(old) {
                    rem_css(self.label, old);
                }
            }
            for new in &wanted {
                if !self.dyn_classes.contains(new) {
                    add_css(self.label, new);
                }
            }
            self.dyn_classes = wanted;
        }
        if self.tooltip_en {
            if p.tooltip != self.last_tooltip {
                if p.tooltip.is_empty() {
                    gtk_widget_set_has_tooltip(self.label, 0);
                } else {
                    let ct = cstr(&p.tooltip);
                    gtk_widget_set_tooltip_text(self.label, ct.as_ptr());
                }
                self.last_tooltip = p.tooltip.clone();
            }
        } else {
            gtk_widget_set_has_tooltip(self.label, 0);
        }
        if !self.last_visible {
            gtk_widget_set_visible(self.label, 1);
            self.last_visible = true;
        }
    }
}

// --- Clock alias (`clock`) ---
struct ClockMod {
    mod_id: String,
    label: *mut c_void,
    strftime_fmt: String,
    last_text: String,
    last_font_sig: u64,
    act: ActionCfg,
}

impl ClockMod {
    unsafe fn new(
        mod_id: &str,
        cfg: &Value,
        style: &BarStyle,
        output_name: &str,
        wake_cb: Rc<dyn Fn(&str)>,
    ) -> Self {
        let label = gtk_label_new(c"".as_ptr());
        gtk_widget_set_name(label, c"clock".as_ptr());
        gtk_label_set_single_line_mode(label, 1);
        gtk_label_set_yalign(label, 0.5);
        gtk_widget_set_valign(label, GTK_ALIGN_FILL);
        gtk_widget_set_vexpand(label, 1);
        for c in base_classes_from_cfg(cfg, "module-nc") {
            add_css(label, &c);
        }
        let act = ActionCfg::from_value(mod_id, cfg, output_name, style.waybar_compat, wake_cb);
        attach_pointer_controllers(label, &act, None);
        let raw_fmt = cfg.get("format").and_then(Value::as_str).unwrap_or("{:%H:%M}");
        let strftime_fmt = if let Some(s) = raw_fmt.strip_prefix("{:").and_then(|x| x.strip_suffix('}')) {
            s.to_string()
        } else {
            raw_fmt.to_string()
        };
        let mut m = Self {
            mod_id: mod_id.to_string(),
            label,
            strftime_fmt,
            last_text: String::new(),
            last_font_sig: 0,
            act,
        };
        let icon_scale = (style.icon_size_pct as f64 / 100.0).clamp(0.7, 1.6);
        m.tick(icon_scale, 0);
        m
    }

    unsafe fn tick(&mut self, icon_scale: f64, font_sig: u64) {
        let ts = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap_or_default()
            .as_secs() as libc::time_t;
        let mut tm: libc::tm = std::mem::zeroed();
        libc::localtime_r(&ts, &mut tm);
        let mut buf = [0u8; 96];
        let cf = cstr(&self.strftime_fmt);
        let n = libc::strftime(buf.as_mut_ptr() as *mut c_char, buf.len(), cf.as_ptr(), &tm);
        let txt = String::from_utf8_lossy(&buf[..n]).into_owned();
        let ready = gtk_widget_get_height(self.label) > 2;
        let style_dirty = ready && font_sig != 0 && self.last_font_sig != font_sig;
        if txt != self.last_text || style_dirty {
            set_label_scaled(self.label, &txt, false, icon_scale);
            self.last_text = txt;
            self.last_font_sig = if ready { font_sig } else { 0 };
        }
    }
}

// --- Focused Window title module (`*/window`) ---
struct WindowTitleMod {
    label: *mut c_void,
    format: String,
    last_text: String,
    last_font_sig: u64,
    last_visible: bool,
}

impl WindowTitleMod {
    unsafe fn new(cfg: &Value) -> Self {
        let label = gtk_label_new(c"".as_ptr());
        gtk_widget_set_name(label, c"window".as_ptr());
        gtk_label_set_single_line_mode(label, 1);
        gtk_label_set_yalign(label, 0.5);
        gtk_widget_set_valign(label, GTK_ALIGN_FILL);
        gtk_widget_set_vexpand(label, 1);
        let max_len = cfg.get("max-length").and_then(Value::as_i64).unwrap_or(96).clamp(12, 240) as i32;
        gtk_label_set_max_width_chars(label, max_len);
        gtk_label_set_ellipsize(label, PANGO_ELLIPSIZE_END);
        gtk_widget_set_visible(label, 0);
        Self {
            label,
            format: cfg.get("format").and_then(Value::as_str).unwrap_or("{title}").to_string(),
            last_text: String::new(),
            last_font_sig: 0,
            last_visible: false,
        }
    }

    unsafe fn apply(&mut self, comp: &CompositorSnapshot, icon_scale: f64, font_sig: u64) {
        let raw = comp.focused_title.trim();
        if raw.is_empty() {
            if self.last_visible {
                gtk_widget_set_visible(self.label, 0);
                self.last_visible = false;
            }
            return;
        }
        let txt = self
            .format
            .replace("{title}", raw)
            .replace("{app_id}", comp.focused_app_id.trim())
            .replace("{}", raw);
        let ready = gtk_widget_get_height(self.label) > 2;
        let style_dirty = ready && self.last_font_sig != font_sig;
        if txt != self.last_text || style_dirty {
            set_label_scaled(self.label, &txt, false, icon_scale);
            self.last_text = txt;
            self.last_font_sig = if ready { font_sig } else { 0 };
        }
        if !self.last_visible {
            gtk_widget_set_visible(self.label, 1);
            self.last_visible = true;
        }
    }
}

// --- Incremental WorkspacesModule (`*/workspaces`, `river/tags`) ---
struct WsBtnSlot {
    btn: *mut c_void,
    label: *mut c_void,
    click_target: WsClickTarget,
    last_text: String,
    last_active: bool,
    last_focused: bool,
    last_occupied: bool,
    last_urgent: bool,
    last_single: bool,
    last_scale: f64,
}

extern "C" fn on_ws_btn_pressed(
    gesture: *mut c_void,
    _n_press: c_int,
    _x: c_double,
    _y: c_double,
    data: *mut c_void,
) {
    let tgt = unsafe { &*(data as *const Rc<RefCell<(String, i32, u64, String, bool)>>) };
    let (comp, idx, id, out, is_single) = tgt.borrow().clone();
    let btn = unsafe { gtk_gesture_single_get_current_button(gesture) };
    if is_single {
        if btn == 1 {
            step_workspace(&comp, 1);
        } else if btn == 3 {
            step_workspace(&comp, -1);
        }
    } else if btn == 1 {
        focus_workspace(&comp, idx, id, &out);
    }
}

extern "C" fn on_ws_scroll(
    _ctrl: *mut c_void,
    _dx: c_double,
    dy: c_double,
    data: *mut c_void,
) -> c_int {
    let comp = unsafe { &*(data as *const Rc<RefCell<String>>) };
    if dy < 0.0 {
        step_workspace(&comp.borrow(), -1);
        return 1;
    }
    if dy > 0.0 {
        step_workspace(&comp.borrow(), 1);
        return 1;
    }
    0
}

struct WorkspacesMod {
    mod_id: String,
    box_w: *mut c_void,
    output_name: String,
    all_outputs: bool,
    format: String,
    format_icons: Option<Value>,
    comp_name: Rc<RefCell<String>>,
    buttons: Vec<WsBtnSlot>,
    last_single_mode: bool,
    last_visible: bool,
}

impl WorkspacesMod {
    unsafe fn new(mod_id: &str, cfg: &Value, output_name: &str) -> Self {
        let box_w = gtk_box_new(GTK_ORIENTATION_HORIZONTAL, 0);
        gtk_widget_set_name(box_w, c"workspaces".as_ptr());
        gtk_widget_set_valign(box_w, GTK_ALIGN_FILL);
        gtk_widget_set_vexpand(box_w, 1);
        for c in base_classes_from_cfg(cfg, "") {
            add_css(box_w, &c);
        }
        let comp_name = Rc::new(RefCell::new(String::from("niri")));
        let sc = gtk_event_controller_scroll_new(
            GTK_EVENT_CONTROLLER_SCROLL_VERTICAL | GTK_EVENT_CONTROLLER_SCROLL_DISCRETE,
        );
        connect_sig(
            sc,
            "scroll",
            std::mem::transmute::<
                extern "C" fn(*mut c_void, c_double, c_double, *mut c_void) -> c_int,
                GCallback,
            >(on_ws_scroll),
            Rc::clone(&comp_name),
        );
        gtk_widget_add_controller(box_w, sc);
        Self {
            mod_id: mod_id.to_string(),
            box_w,
            output_name: output_name.to_string(),
            all_outputs: cfg.get("all-outputs").and_then(Value::as_bool).unwrap_or(false),
            format: cfg.get("format").and_then(Value::as_str).unwrap_or("{icon}").to_string(),
            format_icons: cfg.get("format-icons").cloned(),
            comp_name,
            buttons: Vec::new(),
            last_single_mode: false,
            last_visible: true,
        }
    }

    fn ws_label(&self, ws: &WorkspaceInfo, style: &BarStyle) -> String {
        match style.workspace_icon_style.as_str() {
            "numbers" => return ws.idx.to_string(),
            "bars" => return if ws.is_active || ws.is_focused { "\u{2501}\u{2501}" } else { "\u{2500}" }.into(),
            _ => {}
        }
        let ic = if let Some(obj) = self.format_icons.as_ref().and_then(Value::as_object) {
            obj.get(&ws.name)
                .or_else(|| obj.get(&ws.idx.to_string()))
                .or_else(|| if ws.is_focused { obj.get("focused") } else { None })
                .or_else(|| if ws.is_active { obj.get("active") } else { None })
                .or_else(|| obj.get("default"))
                .and_then(Value::as_str)
                .unwrap_or("\u{f111}")
                .to_string()
        } else if ws.name.is_empty() {
            "\u{f111}".into()
        } else {
            ws.name.clone()
        };
        self.format
            .replace("{icon}", &ic)
            .replace("{name}", &ws.name)
            .replace("{index}", &ws.idx.to_string())
            .replace("{output}", &ws.output)
    }

    unsafe fn ensure_btn_count(&mut self, want: usize) {
        while self.buttons.len() > want {
            if let Some(old) = self.buttons.pop() {
                gtk_box_remove(self.box_w, old.btn);
            }
        }
        while self.buttons.len() < want {
            let btn = gtk_button_new();
            gtk_button_set_has_frame(btn, 0);
            gtk_widget_set_focusable(btn, 0);
            gtk_widget_set_valign(btn, GTK_ALIGN_CENTER);
            gtk_widget_set_cursor_from_name(btn, c"pointer".as_ptr());
            let label = gtk_label_new(c"".as_ptr());
            gtk_label_set_single_line_mode(label, 1);
            gtk_label_set_yalign(label, 0.5);
            gtk_button_set_child(btn, label);

            let click_target = Rc::new(RefCell::new((String::new(), 1, 0u64, String::new(), false)));
            let g = gtk_gesture_click_new();
            gtk_gesture_single_set_button(g, 0);
            connect_sig(
                g,
                "pressed",
                std::mem::transmute::<
                    extern "C" fn(*mut c_void, c_int, c_double, c_double, *mut c_void),
                    GCallback,
                >(on_ws_btn_pressed),
                Rc::clone(&click_target),
            );
            gtk_widget_add_controller(btn, g);
            gtk_box_append(self.box_w, btn);
            self.buttons.push(WsBtnSlot {
                btn,
                label,
                click_target,
                last_text: String::new(),
                last_active: false,
                last_focused: false,
                last_occupied: false,
                last_urgent: false,
                last_single: false,
                last_scale: 0.0,
            });
        }
    }

    unsafe fn apply(&mut self, comp: &CompositorSnapshot, style: &BarStyle) {
        *self.comp_name.borrow_mut() = comp.compositor.clone();
        let ws_count = style.workspace_count.clamp(1, 10);
        if ws_count <= 1 {
            if self.last_visible {
                gtk_widget_set_visible(self.box_w, 0);
                self.last_visible = false;
            }
            return;
        }
        let filtered: Vec<&WorkspaceInfo> = comp
            .workspaces
            .iter()
            .filter(|w| self.all_outputs || self.output_name.is_empty() || w.output == self.output_name)
            .collect();

        let mut slots: Vec<WorkspaceInfo> = Vec::with_capacity(ws_count);
        let mut active_pos: Option<usize> = None;
        for i in 1..=(ws_count as i32) {
            let ws = filtered
                .iter()
                .find(|w| w.idx == i)
                .map(|w| (*w).clone())
                .unwrap_or_else(|| WorkspaceInfo {
                    id: 0,
                    idx: i,
                    name: i.to_string(),
                    output: self.output_name.clone(),
                    is_active: false,
                    is_focused: false,
                    is_urgent: false,
                    is_occupied: false,
                });
            if active_pos.is_none() && (ws.is_focused || ws.is_active) {
                active_pos = Some((i - 1) as usize);
            }
            slots.push(ws);
        }
        if filtered.is_empty() {
            slots[0].is_active = true;
            slots[0].is_focused = true;
            active_pos = Some(0);
        }
        let act_i = active_pos.unwrap_or(0);
        let single = style.workspace_style == "single";
        let icon_scale = (style.icon_size_pct as f64 / 100.0).clamp(0.7, 1.6);

        if single != self.last_single_mode {
            if single {
                add_css(self.box_w, "ws-single-mode");
            } else {
                rem_css(self.box_w, "ws-single-mode");
            }
            self.last_single_mode = single;
        }

        if single {
            let cur = &slots[act_i];
            let ic = self
                .format_icons
                .as_ref()
                .and_then(Value::as_object)
                .and_then(|o| o.get("focused").or_else(|| o.get("active")).or_else(|| o.get("default")))
                .and_then(Value::as_str)
                .unwrap_or("\u{f111}");
            let txt = format!("{ic} {}/{}", cur.idx, slots.len());
            self.ensure_btn_count(1);
            let b = &mut self.buttons[0];
            *b.click_target.borrow_mut() = (comp.compositor.clone(), cur.idx, cur.id, cur.output.clone(), true);
            sync_ws_btn(b, &txt, true, cur.is_focused, true, cur.is_urgent, true, icon_scale);
        } else {
            self.ensure_btn_count(slots.len());
            for (slot, ws) in self.buttons.iter_mut().zip(slots.iter()) {
                let txt = if style.workspace_icon_style == "numbers" {
                    ws.idx.to_string()
                } else if style.workspace_icon_style == "bars" {
                    if ws.is_active || ws.is_focused { "\u{2501}\u{2501}".into() } else { "\u{2500}".into() }
                } else {
                    let ic = self
                        .format_icons
                        .as_ref()
                        .and_then(Value::as_object)
                        .and_then(|o| {
                            o.get(&ws.name)
                                .or_else(|| o.get(&ws.idx.to_string()))
                                .or_else(|| if ws.is_focused { o.get("focused") } else { None })
                                .or_else(|| if ws.is_active { o.get("active") } else { None })
                                .or_else(|| o.get("default"))
                        })
                        .and_then(Value::as_str)
                        .unwrap_or("\u{f111}");
                    self.format
                        .replace("{icon}", ic)
                        .replace("{name}", &ws.name)
                        .replace("{index}", &ws.idx.to_string())
                        .replace("{output}", &ws.output)
                };
                *slot.click_target.borrow_mut() =
                    (comp.compositor.clone(), ws.idx, ws.id, ws.output.clone(), false);
                sync_ws_btn(
                    slot,
                    &txt,
                    ws.is_active,
                    ws.is_focused,
                    ws.is_occupied,
                    ws.is_urgent,
                    false,
                    icon_scale,
                );
            }
        }
        let _ = Self::ws_label;
        if !self.last_visible {
            gtk_widget_set_visible(self.box_w, 1);
            self.last_visible = true;
        }
    }

    fn focus_items(&self) -> Vec<FocusItem> {
        if !self.last_visible {
            return Vec::new();
        }
        self.buttons
            .iter()
            .map(|b| {
                let (comp, idx, id, out, is_single) = b.click_target.borrow().clone();
                FocusItem {
                    id: format!("{}:{}", self.mod_id, if is_single { "single".into() } else { idx.to_string() }),
                    widget: b.btn,
                    action: if is_single {
                        FocusAction::WsSingle { compositor: comp }
                    } else {
                        FocusAction::WsSlot { compositor: comp, idx, id, output: out }
                    },
                }
            })
            .collect()
    }
}

#[allow(clippy::too_many_arguments)]
unsafe fn sync_ws_btn(
    b: &mut WsBtnSlot,
    txt: &str,
    active: bool,
    focused: bool,
    occupied: bool,
    urgent: bool,
    single: bool,
    icon_scale: f64,
) {
    if txt != b.last_text || (icon_scale - b.last_scale).abs() > 0.01 {
        set_label_scaled(b.label, txt, false, icon_scale);
        b.last_text = txt.to_string();
        b.last_scale = icon_scale;
    }
    if active != b.last_active {
        if active { add_css(b.btn, "active"); } else { rem_css(b.btn, "active"); }
        b.last_active = active;
    }
    if focused != b.last_focused {
        if focused { add_css(b.btn, "focused"); } else { rem_css(b.btn, "focused"); }
        b.last_focused = focused;
    }
    if occupied != b.last_occupied {
        if occupied { add_css(b.btn, "occupied"); } else { rem_css(b.btn, "occupied"); }
        b.last_occupied = occupied;
    }
    if urgent != b.last_urgent {
        if urgent { add_css(b.btn, "urgent"); } else { rem_css(b.btn, "urgent"); }
        b.last_urgent = urgent;
    }
    if single != b.last_single {
        if single { add_css(b.btn, "ws-single"); } else { rem_css(b.btn, "ws-single"); }
        b.last_single = single;
    }
}

// --- Cairo vector DiskSyncBarModule ---
struct DiskSyncDrawState {
    ds: DiskSyncState,
    style: BarStyle,
    phase: f64,
    hovered: Rc<RefCell<bool>>,
}

unsafe fn rounded_rect_path(cr: *mut c_void, x: f64, y: f64, w: f64, h: f64, r: f64) {
    let rad = r.max(0.0).min(w * 0.5).min(h * 0.5);
    cairo_new_sub_path(cr);
    if rad <= 0.01 {
        cairo_rectangle(cr, x, y, w, h);
        return;
    }
    let pi = std::f64::consts::PI;
    cairo_arc(cr, x + w - rad, y + rad, rad, -pi * 0.5, 0.0);
    cairo_arc(cr, x + w - rad, y + h - rad, rad, 0.0, pi * 0.5);
    cairo_arc(cr, x + rad, y + h - rad, rad, pi * 0.5, pi);
    cairo_arc(cr, x + rad, y + rad, rad, pi, pi * 1.5);
    cairo_close_path(cr);
}

fn fmt_bytes_short(b: u64) -> String {
    let bf = b as f64;
    if bf >= 1024.0 * 1024.0 * 1024.0 {
        format!("{:.1}G", bf / (1024.0 * 1024.0 * 1024.0))
    } else if bf >= 1024.0 * 1024.0 {
        format!("{:.0}M", bf / (1024.0 * 1024.0))
    } else if bf >= 1024.0 {
        format!("{:.0}K", bf / 1024.0)
    } else {
        format!("{b}B")
    }
}

extern "C" fn draw_disk_sync(
    area: *mut c_void,
    cr: *mut c_void,
    width: c_int,
    height: c_int,
    data: *mut c_void,
) {
    let w = width as f64;
    let h = height as f64;
    if w <= 8.0 || h <= 6.0 {
        return;
    }
    let st_rc = unsafe { &*(data as *const Rc<RefCell<DiskSyncDrawState>>) };
    let st = st_rc.borrow();
    let s = &st.style;
    let active = st.ds.active;
    let hovered = *st.hovered.borrow();
    let is_foc = unsafe { gtk_widget_has_css_class(area, c"nc-kbd-focus".as_ptr()) != 0 };

    unsafe {
        // GTK4 already paints the widget CSS background/border/box-shadow before draw_func!
        let cy = h * 0.5;
        let side_pad = (w * 0.06).clamp(2.0, 8.0);
        let inner_w = (w - 2.0 * side_pad).max(8.0);
        let icon_scale = (s.icon_size_pct as f64 / 100.0).clamp(0.7, 1.6);
        let icon_px = ((s.font_size_px as f64) * icon_scale).clamp(9.0, 22.0);
        let fd_str = format!("{}, Symbols Nerd Font {:.1}px", s.font_family.replace('\'', ""), icon_px);
        let cfd = cstr(&fd_str);
        let fd = pango_font_description_from_string(cfd.as_ptr());
        let icon_lay = pango_cairo_create_layout(cr);
        pango_layout_set_font_description(icon_lay, fd);
        let icon_ch = c"\xef\x82\xa0"; // \uf0a0
        pango_layout_set_text(icon_lay, icon_ch.as_ptr(), -1);
        let (mut iw, mut ih) = (0, 0);
        pango_layout_get_pixel_size(icon_lay, &mut iw, &mut ih);
        let ic_w = iw as f64;
        let ic_h = ih as f64;
        pango_font_description_free(fd);

        let gap = 6.0;
        let mut txt_lay: *mut c_void = ptr::null_mut();
        let (mut tw, mut th) = (0.0f64, 0.0f64);
        if s.disk_sync_show_text {
            let label_s = if active {
                let ps = fmt_bytes_short(st.ds.pending_bytes);
                if st.ds.indeterminate {
                    ps
                } else {
                    format!("{:.0}%", st.ds.progress_pct)
                }
            } else {
                "OK".into()
            };
            let tfd_s = format!("{} Bold {}px", s.font_family.replace('\'', ""), (s.font_size_px - 1).max(9));
            let ctfd = cstr(&tfd_s);
            let tfd = pango_font_description_from_string(ctfd.as_ptr());
            let lay = pango_cairo_create_layout(cr);
            pango_layout_set_font_description(lay, tfd);
            let cls = cstr(&label_s);
            pango_layout_set_text(lay, cls.as_ptr(), -1);
            let (mut lw, mut lh) = (0, 0);
            pango_layout_get_pixel_size(lay, &mut lw, &mut lh);
            pango_font_description_free(tfd);
            if (lw as f64) <= (inner_w - ic_w - gap - 18.0 - gap) {
                txt_lay = lay;
                tw = lw as f64;
                th = lh as f64;
            } else {
                g_object_unref(lay);
            }
        }

        let avail = inner_w - ic_w - gap - if !txt_lay.is_null() { tw + gap } else { 0.0 };
        let bar_len = (s.disk_sync_bar_width as f64).min(avail.max(14.0)).max(14.0);
        let bar_h = (h * 0.42).round().min((h - 6.0).max(6.0)).max(6.0);
        let total_w = ic_w + gap + bar_len + if !txt_lay.is_null() { gap + tw } else { 0.0 };
        let start_x = ((w - total_w) * 0.5).max(0.0);

        let fg_hex = if is_foc && s.focus_ring_style == "solid" {
            "#080a0f"
        } else if active && !hovered && !is_foc {
            &s.attention
        } else {
            &s.focus_val
        };
        let (fr, fg, fb, _) = hex_to_rgba_f(fg_hex, None);
        cairo_set_source_rgba(cr, fr, fg, fb, 0.96);
        let mut ic_ink = PangoRectangle::default();
        let mut ic_log = PangoRectangle::default();
        pango_layout_get_extents(icon_lay, &mut ic_ink, &mut ic_log);
        let ic_y = if ic_ink.height > 0 {
            (cy - (ic_ink.y as f64 + ic_ink.height as f64 * 0.5) / PANGO_SCALE).floor()
        } else {
            (cy - ic_h * 0.5).floor()
        };
        cairo_move_to(cr, start_x, ic_y);
        pango_cairo_show_layout(cr, icon_lay);
        g_object_unref(icon_lay);

        let bx = start_x + ic_w + gap;
        let by = cy - bar_h * 0.5;
        let rad = match s.pill_style.as_str() {
            "pill" => bar_h * 0.5,
            "rounded" => (bar_h * 0.5).min(4.0),
            "flat" => (bar_h * 0.5).min(2.5),
            _ => 0.0,
        };
        rounded_rect_path(cr, bx + 0.5, by + 0.5, bar_len - 1.0, bar_h - 1.0, rad);
        let (tr, tg, tb, _) = hex_to_rgba_f(&s.structure_bg, None);
        cairo_set_source_rgba(cr, tr, tg, tb, if active { 0.85 } else { 0.72 });
        cairo_fill_preserve(cr);
        let brd_hex = if active { &s.attention } else if hovered { &s.focus_val } else { &s.inactive };
        let (br, bg, bb, _) = hex_to_rgba_f(brd_hex, None);
        cairo_set_source_rgba(cr, br, bg, bb, if hovered { 0.82 } else if active { 0.58 } else { 0.65 });
        cairo_set_line_width(cr, 1.0);
        cairo_stroke(cr);

        if !active {
            let dot_r = (bar_h * 0.16).clamp(1.5, 3.0);
            let (vr, vg, vb, _) = hex_to_rgba_f(&s.vitality, None);
            if hovered {
                cairo_set_source_rgba(cr, vr, vg, vb, 0.28);
                cairo_new_sub_path(cr);
                cairo_arc(cr, bx + bar_h * 0.5, by + bar_h * 0.5, dot_r + 1.8, 0.0, TAU);
                cairo_fill(cr);
            }
            cairo_set_source_rgba(cr, vr, vg, vb, if hovered { 1.0 } else { 0.92 });
            cairo_new_sub_path(cr);
            cairo_arc(cr, bx + bar_h * 0.5, by + bar_h * 0.5, dot_r, 0.0, TAU);
            cairo_fill(cr);
        } else {
            let ix = bx + 1.5;
            let iy = by + 1.5;
            let iw2 = (bar_len - 3.0).max(2.0);
            let ih2 = (bar_h - 3.0).max(2.0);
            let ir = (rad - 1.0).max(0.0);
            cairo_save(cr);
            rounded_rect_path(cr, ix, iy, iw2, ih2, ir);
            cairo_clip(cr);
            let c1 = hex_to_rgba_f(&s.attention, None);
            let c2 = hex_to_rgba_f(if st.ds.progress_pct >= 82.0 { &s.vitality } else { &s.intent }, None);
            if st.ds.indeterminate {
                let seg_w = (iw2 * 0.36).max(8.0);
                let seg_x = ix - seg_w + (st.phase % 1.0) * (iw2 + seg_w);
                let pat = cairo_pattern_create_linear(seg_x, 0.0, seg_x + seg_w, 0.0);
                cairo_pattern_add_color_stop_rgba(pat, 0.0, c1.0, c1.1, c1.2, 0.15);
                cairo_pattern_add_color_stop_rgba(pat, 0.5, c2.0, c2.1, c2.2, 0.96);
                cairo_pattern_add_color_stop_rgba(pat, 1.0, c1.0, c1.1, c1.2, 0.25);
                rounded_rect_path(cr, seg_x, iy, seg_w, ih2, ir.min(seg_w * 0.5));
                cairo_set_source(cr, pat);
                cairo_fill(cr);
                cairo_pattern_destroy(pat);
            } else {
                let frac = (st.ds.progress_pct / 100.0).clamp(0.04, 1.0);
                let fill_w = (iw2 * frac).max(iw2.min(ih2));
                let pat = cairo_pattern_create_linear(ix, 0.0, ix + fill_w, 0.0);
                cairo_pattern_add_color_stop_rgba(pat, 0.0, c1.0, c1.1, c1.2, 0.95);
                cairo_pattern_add_color_stop_rgba(pat, 1.0, c2.0, c2.1, c2.2, 0.96);
                rounded_rect_path(cr, ix, iy, fill_w, ih2, ir);
                cairo_set_source(cr, pat);
                cairo_fill(cr);
                cairo_pattern_destroy(pat);
            }
            cairo_restore(cr);
        }

        if !txt_lay.is_null() {
            cairo_set_source_rgba(cr, fr, fg, fb, 0.96);
            let mut t_ink = PangoRectangle::default();
            let mut t_log = PangoRectangle::default();
            pango_layout_get_extents(txt_lay, &mut t_ink, &mut t_log);
            let ty = if t_ink.height > 0 {
                (cy - (t_ink.y as f64 + t_ink.height as f64 * 0.5) / PANGO_SCALE).round()
            } else {
                (cy - th * 0.5).round()
            };
            cairo_move_to(cr, bx + bar_len + gap, ty);
            pango_cairo_show_layout(cr, txt_lay);
            g_object_unref(txt_lay);
        }
    }
}

struct DiskSyncAnimCb {
    area: *mut c_void,
    draw_state: Rc<RefCell<DiskSyncDrawState>>,
    alive: Rc<RefCell<bool>>,
}

extern "C" fn on_ds_anim_tick(data: *mut c_void) -> c_int {
    let cb = unsafe { &*(data as *const DiskSyncAnimCb) };
    if !*cb.alive.borrow() {
        return 0;
    }
    let keep = {
        let mut st = cb.draw_state.borrow_mut();
        if st.ds.active && st.ds.indeterminate {
            st.phase = (st.phase + 0.045) % 1.0;
            true
        } else {
            false
        }
    };
    if keep {
        unsafe { gtk_widget_queue_draw(cb.area); }
        1
    } else {
        0
    }
}

struct DiskSyncMod {
    mod_id: String,
    area: *mut c_void,
    draw_state: Rc<RefCell<DiskSyncDrawState>>,
    hovered: Rc<RefCell<bool>>,
    alive: Rc<RefCell<bool>>,
    anim_tag: u32,
    tooltip_en: bool,
    last_visible: bool,
    last_active: bool,
    last_wait: bool,
    last_btn_w: i32,
    act: ActionCfg,
}

impl DiskSyncMod {
    unsafe fn new(
        mod_id: &str,
        cfg: &Value,
        style: &BarStyle,
        output_name: &str,
        wake_cb: Rc<dyn Fn(&str)>,
    ) -> Self {
        let area = gtk_drawing_area_new();
        let cname = cstr(&widget_css_name(mod_id));
        gtk_widget_set_name(area, cname.as_ptr());
        gtk_widget_set_vexpand(area, 1);
        for c in base_classes_from_cfg(cfg, "module-nc") {
            add_css(area, &c);
        }
        add_css(area, "idle");
        let btn_w = style.disk_sync_btn_width.clamp(48, 280);
        gtk_widget_set_size_request(area, btn_w, -1);

        let hovered = Rc::new(RefCell::new(false));
        let draw_state = Rc::new(RefCell::new(DiskSyncDrawState {
            ds: DiskSyncState::default(),
            style: style.clone(),
            phase: 0.0,
            hovered: Rc::clone(&hovered),
        }));
        let raw_st = Box::into_raw(Box::new(Rc::clone(&draw_state))) as *mut c_void;
        gtk_drawing_area_set_draw_func(
            area,
            Some(draw_disk_sync),
            raw_st,
            Some(drop_box::<Rc<RefCell<DiskSyncDrawState>>>),
        );
        let act = ActionCfg::from_value(mod_id, cfg, output_name, style.waybar_compat, wake_cb);
        attach_pointer_controllers(area, &act, Some(Rc::clone(&hovered)));

        let vis = style.disk_sync_bar_mode != "auto";
        gtk_widget_set_visible(area, i32::from(vis));
        let tooltip_en = cfg.get("tooltip").and_then(Value::as_bool).unwrap_or(true);
        if tooltip_en {
            gtk_widget_set_tooltip_text(area, c"Writeback clean".as_ptr());
        }
        Self {
            mod_id: mod_id.to_string(),
            area,
            draw_state,
            hovered,
            alive: Rc::new(RefCell::new(true)),
            anim_tag: 0,
            tooltip_en,
            last_visible: vis,
            last_active: false,
            last_wait: false,
            last_btn_w: btn_w,
            act,
        }
    }

    unsafe fn stop_anim(&mut self) {
        if self.anim_tag != 0 {
            g_source_remove(self.anim_tag);
            self.anim_tag = 0;
        }
    }

    unsafe fn apply(&mut self, ds: &DiskSyncState, style: &BarStyle) {
        let vis = !(style.disk_sync_bar_mode == "auto" && !ds.active);
        if vis != self.last_visible {
            gtk_widget_set_visible(self.area, i32::from(vis));
            self.last_visible = vis;
        }
        if !vis {
            self.stop_anim();
            return;
        }
        let btn_w = style.disk_sync_btn_width.clamp(48, 280);
        if btn_w != self.last_btn_w {
            gtk_widget_set_size_request(self.area, btn_w, -1);
            self.last_btn_w = btn_w;
        }
        if ds.active != self.last_active {
            if ds.active {
                rem_css(self.area, "idle");
                add_css(self.area, "flushing");
            } else {
                rem_css(self.area, "flushing");
                add_css(self.area, "idle");
            }
            self.last_active = ds.active;
        }
        if ds.has_sync_waiter != self.last_wait {
            if ds.has_sync_waiter {
                add_css(self.area, "sync-wait");
            } else {
                rem_css(self.area, "sync-wait");
            }
            self.last_wait = ds.has_sync_waiter;
        }
        if self.tooltip_en {
            let tip = if ds.active {
                let devs = if ds.devices.is_empty() {
                    "-".into()
                } else {
                    ds.devices.iter().take(2).cloned().collect::<Vec<_>>().join(", ")
                };
                let pct = if ds.indeterminate {
                    "--".into()
                } else {
                    format!("{:.0}%", ds.progress_pct)
                };
                format!("{devs}: {} ({pct}) · {:.1} MB/s", fmt_bytes_short(ds.pending_bytes), ds.rate_mb_s)
            } else {
                "Writeback clean".into()
            };
            let ct = cstr(&tip);
            gtk_widget_set_tooltip_text(self.area, ct.as_ptr());
        }
        let changed = {
            let mut g = self.draw_state.borrow_mut();
            let diff = g.ds != *ds
                || g.style.disk_sync_bar_width != style.disk_sync_bar_width
                || g.style.disk_sync_show_text != style.disk_sync_show_text
                || g.style.pill_style != style.pill_style
                || g.style.icon_size_pct != style.icon_size_pct
                || g.style.intent != style.intent
                || g.style.vitality != style.vitality;
            g.ds = ds.clone();
            g.style = style.clone();
            diff
        };
        if ds.active && ds.indeterminate && style.animations {
            if self.anim_tag == 0 {
                let raw = Box::into_raw(Box::new(DiskSyncAnimCb {
                    area: self.area,
                    draw_state: Rc::clone(&self.draw_state),
                    alive: Rc::clone(&self.alive),
                })) as *mut c_void;
                self.anim_tag = g_timeout_add(65, on_ds_anim_tick, raw);
            }
        } else {
            self.stop_anim();
        }
        if changed {
            gtk_widget_queue_draw(self.area);
        }
    }
}

impl Drop for DiskSyncMod {
    fn drop(&mut self) {
        *self.alive.borrow_mut() = false;
        unsafe { self.stop_anim(); }
    }
}

enum BarModule {
    Custom(CustomTextMod),
    Clock(ClockMod),
    WindowTitle(WindowTitleMod),
    Workspaces(WorkspacesMod),
    DiskSync(DiskSyncMod),
    Group {
        box_w: *mut c_void,
        children: Vec<BarModule>,
    },
}

impl BarModule {
    fn root_widget(&self) -> *mut c_void {
        match self {
            Self::Custom(m) => m.label,
            Self::Clock(m) => m.label,
            Self::WindowTitle(m) => m.label,
            Self::Workspaces(m) => m.box_w,
            Self::DiskSync(m) => m.area,
            Self::Group { box_w, .. } => *box_w,
        }
    }

    unsafe fn clear_hover(&self) {
        match self {
            Self::Custom(m) => rem_css(m.label, "nc-hover"),
            Self::Clock(m) => rem_css(m.label, "nc-hover"),
            Self::WindowTitle(m) => rem_css(m.label, "nc-hover"),
            Self::DiskSync(m) => {
                rem_css(m.area, "nc-hover");
                if *m.hovered.borrow() {
                    *m.hovered.borrow_mut() = false;
                    gtk_widget_queue_draw(m.area);
                }
            }
            Self::Workspaces(_) => {}
            Self::Group { children, .. } => {
                for ch in children {
                    ch.clear_hover();
                }
            }
        }
    }

    unsafe fn sync(
        &mut self,
        store: &StateStore,
        comp: &CompositorSnapshot,
        style: &BarStyle,
    ) {
        let icon_scale = (style.icon_size_pct as f64 / 100.0).clamp(0.7, 1.6);
        let font_sig = style_font_sig(style);
        match self {
            Self::Custom(m) => m.apply_pill(store.pills.get(&m.mod_id), icon_scale, font_sig),
            Self::Clock(m) => m.tick(icon_scale, font_sig),
            Self::WindowTitle(m) => m.apply(comp, icon_scale, font_sig),
            Self::Workspaces(m) => m.apply(comp, style),
            Self::DiskSync(m) => m.apply(&store.disk_sync, style),
            Self::Group { children, .. } => {
                for ch in children {
                    ch.sync(store, comp, style);
                }
            }
        }
    }

    fn collect_focus_items(&self, out: &mut Vec<FocusItem>) {
        match self {
            Self::Custom(m) if m.last_visible && m.act.is_interactive() => {
                out.push(FocusItem {
                    id: m.mod_id.clone(),
                    widget: m.label,
                    action: FocusAction::Cmd(m.act.clone()),
                });
            }
            Self::Clock(m) if m.act.is_interactive() => {
                out.push(FocusItem {
                    id: m.mod_id.clone(),
                    widget: m.label,
                    action: FocusAction::Cmd(m.act.clone()),
                });
            }
            Self::DiskSync(m) if m.last_visible && m.act.is_interactive() => {
                out.push(FocusItem {
                    id: m.mod_id.clone(),
                    widget: m.area,
                    action: FocusAction::Cmd(m.act.clone()),
                });
            }
            Self::Workspaces(m) => out.extend(m.focus_items()),
            Self::Group { children, .. } => {
                for ch in children {
                    ch.collect_focus_items(out);
                }
            }
            _ => {}
        }
    }
}

pub fn extract_panel_id(cfg: &Value) -> String {
    if let Some(p) = cfg.get("panel").and_then(Value::as_str) {
        let t = p.trim();
        if !t.is_empty() {
            return t.to_string();
        }
    }
    if let Some(exec) = cfg.get("exec").and_then(Value::as_str) {
        let toks: Vec<&str> = exec.split_whitespace().collect();
        for (i, tok) in toks.iter().enumerate() {
            if *tok == "nc-bar-agent" || tok.ends_with("/nc-bar-agent") {
                if let Some(pid) = toks.get(i + 1) {
                    return pid.trim_matches(|c| c == '"' || c == '\'').to_string();
                }
            }
        }
    }
    String::new()
}

pub fn collect_module_specs(bar_cfg: &Value) -> Vec<ModuleSpec> {
    let mut seen = HashSet::new();
    let mut specs = Vec::new();
    let mut queue: Vec<String> = Vec::new();
    for key in ["modules-left", "modules-center", "modules-right"] {
        queue.extend(collect_module_list(bar_cfg, key));
    }
    while let Some(mod_id) = queue.pop() {
        if !seen.insert(mod_id.clone()) {
            continue;
        }
        let cfg = bar_cfg.get(&mod_id).unwrap_or(&Value::Null);
        if mod_id.starts_with("group/") {
            if let Some(arr) = cfg.get("modules").and_then(Value::as_array) {
                for ch in arr.iter().filter_map(Value::as_str) {
                    queue.push(ch.to_string());
                }
            }
            continue;
        }
        if mod_id.ends_with("/workspaces")
            || mod_id == "river/tags"
            || mod_id.ends_with("/window")
            || mod_id == "clock"
        {
            continue;
        }
        let panel_id = extract_panel_id(cfg);
        let exec_cmd = cfg.get("exec").and_then(Value::as_str).unwrap_or("").trim().to_string();
        let exec_if = cfg.get("exec-if").and_then(Value::as_str).unwrap_or("").trim().to_string();
        if panel_id.is_empty() && exec_cmd.is_empty() && exec_if.is_empty() && mod_id != "custom/disk_sync" {
            continue;
        }
        let is_once = cfg.get("interval").and_then(Value::as_str) == Some("once");
        let interval_sec = cfg
            .get("interval")
            .and_then(|v| v.as_f64().or_else(|| v.as_i64().map(|i| i as f64)))
            .unwrap_or(2.0);
        let signal_num = cfg.get("signal").and_then(Value::as_i64).map(|i| i as i32);
        specs.push(ModuleSpec {
            mod_id,
            panel_id,
            exec_cmd,
            exec_if,
            return_type: cfg.get("return-type").and_then(Value::as_str).unwrap_or("").to_string(),
            escape: cfg.get("escape").and_then(Value::as_bool).unwrap_or(false),
            interval_sec,
            signal_num,
            is_once,
        });
    }
    specs
}

pub struct BarWindow {
    pub win: *mut c_void,
    pub output_name: String,
    pub offscreen: bool,
    pub mon_w: i32,
    pub mon_h: i32,
    pub w_mm: i32,
    pub h_mm: i32,
    left_box: *mut c_void,
    center_pre_box: *mut c_void,
    center_box: *mut c_void,
    center_post_box: *mut c_void,
    right_box: *mut c_void,
    left_half: *mut c_void,
    right_half: *mut c_void,
    modules: Vec<BarModule>,
    position: String,
    pub kbd_focused: bool,
    focus_idx: isize,
    focus_widget: *mut c_void,
    on_last_target: Rc<dyn Fn(&str)>,
    wake_cb: Rc<dyn Fn(&str)>,
}

impl BarWindow {
    #[allow(clippy::too_many_arguments)]
    pub unsafe fn new(
        bar_cfg: &Value,
        style: &BarStyle,
        monitor: *mut c_void,
        output_name: String,
        dims: (i32, i32, i32, i32),
        offscreen: bool,
        on_last_target: Rc<dyn Fn(&str)>,
        wake_cb: Rc<dyn Fn(&str)>,
    ) -> Rc<RefCell<Self>> {
        let win = gtk_window_new();
        gtk_window_set_title(win, c"nc-bar".as_ptr());
        gtk_widget_set_name(win, c"nc-bar".as_ptr());
        gtk_window_set_decorated(win, 0);

        let (mon_w, mon_h, w_mm, h_mm) = dims;
        let density = density_class_for_monitor(mon_w, mon_h, w_mm, h_mm);
        if !density.is_empty() {
            add_css(win, density);
        }

        if !offscreen && gtk_layer_is_supported() != 0 {
            gtk_layer_init_for_window(win);
            gtk_layer_set_namespace(win, c"nc-bar".as_ptr());
            gtk_layer_set_anchor(win, EDGE_LEFT, 1);
            gtk_layer_set_anchor(win, EDGE_RIGHT, 1);
            if !monitor.is_null() {
                gtk_layer_set_monitor(win, monitor);
            }
            apply_layer_props(win, bar_cfg, style, density);
            gtk_layer_auto_exclusive_zone_enable(win);
            gtk_layer_set_keyboard_mode(win, KEYBOARD_NONE);
        }

        let base_h = bar_cfg.get("height").and_then(Value::as_i64).unwrap_or(36) as i32;
        let eff_h = effective_bar_height(base_h, density);
        gtk_widget_set_size_request(win, if offscreen { mon_w } else { -1 }, eff_h);

        let spacing = bar_cfg.get("spacing").and_then(Value::as_i64).unwrap_or(2) as i32;
        let root = gtk_center_box_new();
        add_css(root, "horizontal");
        gtk_widget_set_hexpand(root, 1);
        gtk_widget_set_vexpand(root, 1);
        gtk_widget_set_valign(root, GTK_ALIGN_FILL);

        let left_half = gtk_box_new(GTK_ORIENTATION_HORIZONTAL, spacing);
        gtk_widget_set_hexpand(left_half, 1);
        let right_half = gtk_box_new(GTK_ORIENTATION_HORIZONTAL, spacing);
        gtk_widget_set_hexpand(right_half, 1);

        let left_box = gtk_box_new(GTK_ORIENTATION_HORIZONTAL, spacing);
        add_css(left_box, "modules-left");
        gtk_widget_set_halign(left_box, GTK_ALIGN_START);

        let sp_left = gtk_box_new(GTK_ORIENTATION_HORIZONTAL, 0);
        gtk_widget_set_hexpand(sp_left, 1);

        let center_pre_box = gtk_box_new(GTK_ORIENTATION_HORIZONTAL, spacing);
        add_css(center_pre_box, "modules-center");
        gtk_widget_set_halign(center_pre_box, GTK_ALIGN_END);

        let center_box = gtk_box_new(GTK_ORIENTATION_HORIZONTAL, spacing);
        add_css(center_box, "modules-center");
        gtk_widget_set_halign(center_box, GTK_ALIGN_CENTER);

        let center_post_box = gtk_box_new(GTK_ORIENTATION_HORIZONTAL, spacing);
        add_css(center_post_box, "modules-center");
        gtk_widget_set_halign(center_post_box, GTK_ALIGN_START);

        let sp_right = gtk_box_new(GTK_ORIENTATION_HORIZONTAL, 0);
        gtk_widget_set_hexpand(sp_right, 1);

        let right_box = gtk_box_new(GTK_ORIENTATION_HORIZONTAL, spacing);
        add_css(right_box, "modules-right");
        gtk_widget_set_halign(right_box, GTK_ALIGN_END);

        gtk_box_append(left_half, left_box);
        gtk_box_append(left_half, sp_left);
        gtk_box_append(left_half, center_pre_box);

        gtk_box_append(right_half, center_post_box);
        gtk_box_append(right_half, sp_right);
        gtk_box_append(right_half, right_box);

        gtk_center_box_set_start_widget(root, left_half);
        gtk_center_box_set_center_widget(root, center_box);
        gtk_center_box_set_end_widget(root, right_half);
        gtk_window_set_child(win, root);

        let bw = Rc::new(RefCell::new(Self {
            win,
            output_name,
            offscreen,
            mon_w,
            mon_h,
            w_mm,
            h_mm,
            left_box,
            center_pre_box,
            center_box,
            center_post_box,
            right_box,
            left_half,
            right_half,
            modules: Vec::new(),
            position: bar_cfg.get("position").and_then(Value::as_str).unwrap_or("top").to_ascii_lowercase(),
            kbd_focused: false,
            focus_idx: -1,
            focus_widget: ptr::null_mut(),
            on_last_target,
            wake_cb,
        }));

        // Keyboard controller
        let kc = gtk_event_controller_key_new();
        connect_sig(
            kc,
            "key-pressed",
            std::mem::transmute::<
                extern "C" fn(*mut c_void, c_uint, c_uint, c_uint, *mut c_void) -> c_int,
                GCallback,
            >(on_win_key_pressed),
            Rc::clone(&bw),
        );
        gtk_widget_add_controller(win, kc);

        // Focus-out exits bar keyboard capture
        let fc = gtk_event_controller_focus_new();
        connect_sig(
            fc,
            "leave",
            std::mem::transmute::<extern "C" fn(*mut c_void, *mut c_void), GCallback>(on_win_focus_leave),
            Rc::clone(&bw),
        );
        gtk_widget_add_controller(win, fc);

        // Pointer leave clears stuck hover state
        let mc = gtk_event_controller_motion_new();
        connect_sig(
            mc,
            "leave",
            std::mem::transmute::<extern "C" fn(*mut c_void, *mut c_void), GCallback>(on_win_motion_leave),
            Rc::clone(&bw),
        );
        gtk_widget_add_controller(win, mc);

        bw.borrow_mut().rebuild_modules(bar_cfg, style);
        if !offscreen {
            gtk_window_present(win);
        }
        bw
    }

    pub unsafe fn apply_config(&mut self, bar_cfg: &Value, style: &BarStyle) {
        let density = density_class_for_monitor(self.mon_w, self.mon_h, self.w_mm, self.h_mm);
        for dc in DENSITY_CLASSES {
            if dc == density {
                add_css(self.win, dc);
            } else {
                rem_css(self.win, dc);
            }
        }
        self.position = bar_cfg
            .get("position")
            .and_then(Value::as_str)
            .unwrap_or("top")
            .to_ascii_lowercase();
        if !self.offscreen && gtk_layer_is_supported() != 0 {
            apply_layer_props(self.win, bar_cfg, style, density);
        }
        let base_h = bar_cfg.get("height").and_then(Value::as_i64).unwrap_or(36) as i32;
        let eff_h = effective_bar_height(base_h, density);
        gtk_widget_set_size_request(self.win, if self.offscreen { self.mon_w } else { -1 }, eff_h);
        let spacing = bar_cfg.get("spacing").and_then(Value::as_i64).unwrap_or(2) as i32;
        for b in [
            self.left_half,
            self.right_half,
            self.left_box,
            self.center_pre_box,
            self.center_box,
            self.center_post_box,
            self.right_box,
        ] {
            gtk_box_set_spacing(b, spacing);
        }
        self.rebuild_modules(bar_cfg, style);
        gtk_widget_queue_resize(self.win);
    }

    unsafe fn clear_box(box_w: *mut c_void) {
        loop {
            let ch = gtk_widget_get_first_child(box_w);
            if ch.is_null() {
                break;
            }
            gtk_box_remove(box_w, ch);
        }
    }

    pub unsafe fn rebuild_modules(&mut self, bar_cfg: &Value, style: &BarStyle) {
        self.exit_focus();
        self.modules.clear();
        for b in [
            self.left_box,
            self.center_pre_box,
            self.center_box,
            self.center_post_box,
            self.right_box,
        ] {
            Self::clear_box(b);
        }

        let left_mods = collect_module_list(bar_cfg, "modules-left");
        let center_mods = collect_module_list(bar_cfg, "modules-center");
        let right_mods = collect_module_list(bar_cfg, "modules-right");

        let (pre_mods, anchor_mods, post_mods) = if style.center_mode == "block" {
            (Vec::new(), center_mods, Vec::new())
        } else if let Some(idx) = center_mods.iter().position(|m| m == "custom/calendar" || m == "clock") {
            (
                center_mods[..idx].to_vec(),
                vec![center_mods[idx].clone()],
                center_mods[idx + 1..].to_vec(),
            )
        } else {
            (Vec::new(), center_mods, Vec::new())
        };

        for (list, container) in [
            (&left_mods, self.left_box),
            (&pre_mods, self.center_pre_box),
            (&anchor_mods, self.center_box),
            (&post_mods, self.center_post_box),
            (&right_mods, self.right_box),
        ] {
            for mod_id in list {
                let m = self.build_module(mod_id, bar_cfg, style);
                gtk_box_append(container, m.root_widget());
                self.modules.push(m);
            }
        }
        gtk_widget_set_visible(self.center_pre_box, i32::from(!pre_mods.is_empty()));
        gtk_widget_set_visible(self.center_post_box, i32::from(!post_mods.is_empty()));
    }

    unsafe fn build_module(&self, mod_id: &str, bar_cfg: &Value, style: &BarStyle) -> BarModule {
        let cfg = bar_cfg.get(mod_id).unwrap_or(&Value::Null);
        if mod_id.starts_with("group/") {
            let box_w = gtk_box_new(GTK_ORIENTATION_HORIZONTAL, 4);
            let cn = cstr(&widget_css_name(mod_id));
            gtk_widget_set_name(box_w, cn.as_ptr());
            let mut children = Vec::new();
            if let Some(arr) = cfg.get("modules").and_then(Value::as_array) {
                for ch_id in arr.iter().filter_map(Value::as_str) {
                    let ch = self.build_module(ch_id, bar_cfg, style);
                    gtk_box_append(box_w, ch.root_widget());
                    children.push(ch);
                }
            }
            return BarModule::Group { box_w, children };
        }
        if mod_id.ends_with("/workspaces") || mod_id == "river/tags" {
            return BarModule::Workspaces(WorkspacesMod::new(mod_id, cfg, &self.output_name));
        }
        if mod_id.ends_with("/window") {
            return BarModule::WindowTitle(WindowTitleMod::new(cfg));
        }
        if mod_id == "clock" {
            return BarModule::Clock(ClockMod::new(
                mod_id,
                cfg,
                style,
                &self.output_name,
                Rc::clone(&self.wake_cb),
            ));
        }
        let pid = extract_panel_id(cfg);
        if mod_id == "custom/disk_sync" || pid == "disk_sync" {
            return BarModule::DiskSync(DiskSyncMod::new(
                mod_id,
                cfg,
                style,
                &self.output_name,
                Rc::clone(&self.wake_cb),
            ));
        }
        let has_poller = !pid.is_empty()
            || cfg.get("exec").and_then(Value::as_str).is_some_and(|s| !s.trim().is_empty())
            || cfg.get("exec-if").and_then(Value::as_str).is_some_and(|s| !s.trim().is_empty());
        BarModule::Custom(CustomTextMod::new(
            mod_id,
            cfg,
            has_poller,
            style,
            &self.output_name,
            Rc::clone(&self.wake_cb),
        ))
    }

    pub unsafe fn sync_all(
        &mut self,
        store: &StateStore,
        comp: &CompositorSnapshot,
        style: &BarStyle,
    ) {
        for m in &mut self.modules {
            m.sync(store, comp, style);
        }
        if self.kbd_focused
            && !self.focus_widget.is_null()
            && (gtk_widget_get_parent(self.focus_widget).is_null()
                || gtk_widget_get_visible(self.focus_widget) == 0)
        {
            let idx = self.focus_idx.max(0);
            self.apply_focus_idx(idx);
        }
    }

    fn collect_focus_items(&self) -> Vec<FocusItem> {
        let mut out = Vec::new();
        for m in &self.modules {
            m.collect_focus_items(&mut out);
        }
        out
    }

    unsafe fn clear_focus_css(&mut self) {
        if !self.focus_widget.is_null() {
            rem_css(self.focus_widget, "nc-kbd-focus");
            gtk_widget_queue_draw(self.focus_widget);
            self.focus_widget = ptr::null_mut();
        }
    }

    unsafe fn apply_focus_idx(&mut self, idx: isize) -> bool {
        let items = self.collect_focus_items();
        if items.is_empty() {
            self.clear_focus_css();
            self.focus_idx = -1;
            return false;
        }
        let n = items.len() as isize;
        let clamped = ((idx % n) + n) % n;
        self.focus_idx = clamped;
        let w = items[clamped as usize].widget;
        self.clear_focus_css();
        self.focus_widget = w;
        add_css(w, "nc-kbd-focus");
        gtk_widget_queue_draw(w);
        true
    }

    pub unsafe fn enter_focus(&mut self, target_id: &str) -> bool {
        notify_popup_compositor_switch();
        let items = self.collect_focus_items();
        if items.is_empty() {
            return false;
        }
        let want = target_id.trim();
        let chosen = if !want.is_empty() {
            items
                .iter()
                .position(|it| it.id == want)
                .or_else(|| items.iter().position(|it| it.id.starts_with(want)))
                .unwrap_or(0)
        } else {
            0
        };
        self.kbd_focused = true;
        if !self.offscreen && gtk_layer_is_supported() != 0 {
            gtk_layer_set_keyboard_mode(self.win, KEYBOARD_EXCLUSIVE);
            gtk_window_present(self.win);
        }
        self.apply_focus_idx(chosen as isize)
    }

    pub unsafe fn exit_focus(&mut self) {
        self.kbd_focused = false;
        self.focus_idx = -1;
        self.clear_focus_css();
        if !self.offscreen && gtk_layer_is_supported() != 0 {
            gtk_layer_set_keyboard_mode(self.win, KEYBOARD_NONE);
        }
    }

    unsafe fn activate(&mut self, item: &FocusItem, secondary: bool) {
        let base = if item.id.contains("/workspaces:") || item.id.starts_with("river/tags:") {
            item.id.split(':').next().unwrap_or(&item.id)
        } else {
            &item.id
        };
        (self.on_last_target)(base);
        self.exit_focus();
        match &item.action {
            FocusAction::Cmd(act) => {
                let raw = if secondary && !act.on_click_right.is_empty() {
                    &act.on_click_right
                } else {
                    &act.on_click
                };
                act.run(raw, true);
            }
            FocusAction::WsSlot { compositor, idx, id, output } => {
                focus_workspace(compositor, *idx, *id, output);
            }
            FocusAction::WsSingle { compositor } => {
                step_workspace(compositor, if secondary { -1 } else { 1 });
            }
        }
    }

    unsafe fn handle_key(&mut self, kv: c_uint, state: c_uint) -> bool {
        if !self.kbd_focused {
            return false;
        }
        let shift = (state & GDK_SHIFT_MASK) != 0;
        let ctrl = (state & GDK_CONTROL_MASK) != 0;
        if kv == KEY_ESCAPE {
            self.exit_focus();
            return true;
        }
        if (kv == KEY_SLASH && !shift) || (ctrl && (kv == KEY_F_LOWER || kv == KEY_F_UPPER)) {
            self.exit_focus();
            spawn_detached("nc-ctl settings --kbd --search", &self.output_name, false);
            return true;
        }
        let items = self.collect_focus_items();
        if items.is_empty() {
            self.exit_focus();
            return true;
        }
        if kv == KEY_RIGHT || (kv == KEY_TAB && !shift) {
            self.apply_focus_idx(self.focus_idx + 1);
            return true;
        }
        if kv == KEY_LEFT || kv == KEY_ISO_LEFT_TAB || (kv == KEY_TAB && shift) {
            self.apply_focus_idx(self.focus_idx - 1);
            return true;
        }
        if kv == KEY_HOME {
            self.apply_focus_idx(0);
            return true;
        }
        if kv == KEY_END {
            self.apply_focus_idx(items.len() as isize - 1);
            return true;
        }
        if let Some(item) = items.get(self.focus_idx.max(0) as usize).cloned() {
            if kv == KEY_RETURN || kv == KEY_KP_ENTER || kv == KEY_SPACE {
                self.activate(&item, shift);
                return true;
            }
            let open_kv = if self.position == "bottom" { KEY_UP } else { KEY_DOWN };
            if kv == open_kv {
                let has_sc = matches!(&item.action, FocusAction::Cmd(a) if a.has_scroll());
                if !has_sc {
                    self.activate(&item, false);
                    return true;
                }
            }
            if kv == KEY_MENU {
                self.activate(&item, true);
                return true;
            }
            if matches!(kv, KEY_PLUS | KEY_EQUAL | KEY_KP_ADD | KEY_UP) {
                match &item.action {
                    FocusAction::Cmd(a) => a.run(&a.on_scroll_up, true),
                    FocusAction::WsSlot { compositor, .. } | FocusAction::WsSingle { compositor } => {
                        step_workspace(compositor, -1);
                    }
                }
                return true;
            }
            if matches!(kv, KEY_MINUS | KEY_KP_SUBTRACT | KEY_DOWN) {
                match &item.action {
                    FocusAction::Cmd(a) => a.run(&a.on_scroll_down, true),
                    FocusAction::WsSlot { compositor, .. } | FocusAction::WsSingle { compositor } => {
                        step_workspace(compositor, 1);
                    }
                }
                return true;
            }
        }
        true
    }

    pub unsafe fn destroy(&mut self) {
        self.modules.clear();
        if !self.win.is_null() {
            gtk_window_destroy(self.win);
            self.win = ptr::null_mut();
        }
    }
}

unsafe fn apply_layer_props(win: *mut c_void, bar_cfg: &Value, style: &BarStyle, density: &str) {
    let layer = match bar_cfg.get("layer").and_then(Value::as_str).unwrap_or("top") {
        "bottom" => LAYER_BOTTOM,
        "overlay" => LAYER_OVERLAY,
        _ => LAYER_TOP,
    };
    gtk_layer_set_layer(win, layer);
    let is_bottom = bar_cfg
        .get("position")
        .and_then(Value::as_str)
        .is_some_and(|p| p.eq_ignore_ascii_case("bottom"));
    gtk_layer_set_anchor(win, EDGE_TOP, i32::from(!is_bottom));
    gtk_layer_set_anchor(win, EDGE_BOTTOM, i32::from(is_bottom));

    let gi = |k: &str| bar_cfg.get(k).and_then(Value::as_i64).unwrap_or(0) as i32;
    let (mt, mb, ml, mr) = if style.layout_style == "docked" {
        (0, 0, 0, 0)
    } else if is_bottom {
        let rb = gi("margin-bottom").max(gi("margin-top"));
        (0, effective_outer_margin(density, rb), effective_outer_margin(density, gi("margin-left")), effective_outer_margin(density, gi("margin-right")))
    } else {
        (effective_outer_margin(density, gi("margin-top")), 0, effective_outer_margin(density, gi("margin-left")), effective_outer_margin(density, gi("margin-right")))
    };
    gtk_layer_set_margin(win, EDGE_TOP, mt);
    gtk_layer_set_margin(win, EDGE_BOTTOM, mb);
    gtk_layer_set_margin(win, EDGE_LEFT, ml);
    gtk_layer_set_margin(win, EDGE_RIGHT, mr);
}

extern "C" fn on_win_key_pressed(
    _ctrl: *mut c_void,
    kv: c_uint,
    _keycode: c_uint,
    state: c_uint,
    data: *mut c_void,
) -> c_int {
    let bw = unsafe { &*(data as *const Rc<RefCell<BarWindow>>) };
    i32::from(unsafe { bw.borrow_mut().handle_key(kv, state) })
}

extern "C" fn on_win_focus_leave(_ctrl: *mut c_void, data: *mut c_void) {
    let bw = unsafe { &*(data as *const Rc<RefCell<BarWindow>>) };
    let mut b = bw.borrow_mut();
    if b.kbd_focused {
        unsafe { b.exit_focus(); }
    }
}

extern "C" fn on_win_motion_leave(_ctrl: *mut c_void, data: *mut c_void) {
    let bw = unsafe { &*(data as *const Rc<RefCell<BarWindow>>) };
    let b = bw.borrow();
    for m in &b.modules {
        unsafe { m.clear_hover(); }
    }
    if let Some(open_panel) = active_popup_marker() {
        send_bar_dismiss(&open_panel, 340, false);
    }
}

pub unsafe fn render_window_to_png(win: *mut c_void, width: i32, height: i32, out_path: &str) -> bool {
    let disp = gdk_display_get_default();
    if disp.is_null() {
        return false;
    }
    gtk_window_set_default_size(win, width, height);
    gtk_widget_set_size_request(win, width, height);
    gtk_window_present(win);

    let ctx = g_main_context_default();
    for _ in 0..40 {
        while g_main_context_pending(ctx) != 0 {
            g_main_context_iteration(ctx, 0);
        }
        std::thread::sleep(std::time::Duration::from_millis(8));
    }
    let mut min_h = 0;
    let mut nat_h = 0;
    gtk_widget_measure(win, 1, width, &mut min_h, &mut nat_h, ptr::null_mut(), ptr::null_mut());
    let final_h = height.max(min_h).max(nat_h).max(24);
    gtk_widget_allocate(win, width, final_h, -1, ptr::null_mut());
    while g_main_context_pending(ctx) != 0 {
        g_main_context_iteration(ctx, 0);
    }

    let paintable = gtk_widget_paintable_new(win);
    let snap = gtk_snapshot_new();
    gdk_paintable_snapshot(paintable, snap, width as f64, final_h as f64);
    let node = gtk_snapshot_to_node(snap);
    g_object_unref(snap);
    g_object_unref(paintable);
    if node.is_null() {
        return false;
    }
    let renderer = gsk_cairo_renderer_new();
    let realized = gsk_renderer_realize_for_display(renderer, disp, ptr::null_mut()) != 0;
    if !realized {
        gsk_render_node_unref(node);
        g_object_unref(renderer);
        return false;
    }
    let vp = GrapheneRect { x: 0.0, y: 0.0, width: width as f32, height: final_h as f32 };
    let tex = gsk_renderer_render_texture(renderer, node, &vp);
    let ok = if !tex.is_null() {
        let co = cstr(out_path);
        let saved = gdk_texture_save_to_png(tex, co.as_ptr()) != 0;
        g_object_unref(tex);
        saved
    } else {
        false
    };
    gsk_renderer_unrealize(renderer);
    g_object_unref(renderer);
    gsk_render_node_unref(node);
    ok
}

pub fn monitor_info(mon: *mut c_void) -> (String, (i32, i32, i32, i32)) {
    unsafe {
        let mut rect = GdkRectangle::default();
        gdk_monitor_get_geometry(mon, &mut rect);
        let conn = gdk_monitor_get_connector(mon);
        let output = if conn.is_null() {
            String::new()
        } else {
            CStr::from_ptr(conn).to_string_lossy().into_owned()
        };
        let mdl_p = gdk_monitor_get_model(mon);
        let mdl = if mdl_p.is_null() {
            String::new()
        } else {
            CStr::from_ptr(mdl_p).to_string_lossy().into_owned()
        };
        let mut w_mm = gdk_monitor_get_width_mm(mon).max(0);
        let mut h_mm = gdk_monitor_get_height_mm(mon).max(0);
        if output.starts_with("Virtual-")
            || output.starts_with("HEADLESS-")
            || mdl.contains("QEMU")
            || mdl.contains("Virtual")
        {
            w_mm = 0;
            h_mm = 0;
        }
        (output, (rect.width.max(320), rect.height.max(240), w_mm, h_mm))
    }
}

pub fn shared_status_snapshot(
    windows: &[Rc<RefCell<BarWindow>>],
    comp: &Arc<Mutex<CompositorSnapshot>>,
) -> (String, usize, bool) {
    let cname = comp.lock().unwrap().compositor.clone();
    let focused = windows.iter().any(|w| w.borrow().kbd_focused);
    (cname, windows.len(), focused)
}

//! Native Rust GTK4 + `gtk4-layer-shell` panel bar (`nc-bar`).
//! Replaces legacy Python GTK3 multi-thread bar with a single shared `StateBus`,
//! zero-fork native collectors, direct Niri `$NIRI_SOCKET` event stream, and a
//! single persistent Python bridge for drop-in external plugins (`localify`, `spdl`).

mod collectors;
mod compositor;
mod config;
mod ffi;
mod ipc;
mod ui;

use collectors::StateBus;
use compositor::{start_compositor_stream, CompositorSnapshot};
use config::{build_bar_css, density_class_for_monitor, effective_bar_height, load_bar_jsonc, load_bar_style, BarStyle};
use ffi::*;
use ipc::{BarCommand, IpcServer, IpcStatus};
use libc::{c_int, c_uint, c_void};
use nc_common::paths::{bar_lock_path, bar_socket_path};
use nc_common::sys::{set_process_name, try_flock_exclusive};
use serde_json::Value;
use std::cell::RefCell;
use std::collections::VecDeque;
use std::env;
use std::process::{self, Child, Command, Stdio};
use std::ptr;
use std::rc::Rc;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};
use ui::{
    collect_module_specs, cstr, monitor_info, render_window_to_png, shared_status_snapshot,
    BarWindow,
};

struct CliArgs {
    dump_shot: Option<String>,
    focus_target: Option<String>,
    mon_w: i32,
    mon_h: i32,
    diag_in: f64,
    pill_style: Option<String>,
    focus_ring: Option<String>,
    check_layer_shell: bool,
}

fn parse_args() -> CliArgs {
    let mut out = CliArgs {
        dump_shot: None,
        focus_target: None,
        mon_w: 1920,
        mon_h: 1080,
        diag_in: 0.0,
        pill_style: None,
        focus_ring: None,
        check_layer_shell: false,
    };
    let args: Vec<String> = env::args().skip(1).collect();
    let mut i = 0;
    while i < args.len() {
        match args[i].as_str() {
            "-h" | "--help" => {
                println!("Usage: nc-bar [--dump-shot PATH] [--mon-size WxH] [--diag-in IN] [--focus TARGET] [--lang LANG] [--pill-style STYLE] [--focus-ring STYLE] [--check-layer-shell]");
                process::exit(0);
            }
            "--check-layer-shell" => {
                out.check_layer_shell = true;
                i += 1;
            }
            "--dump-shot" if i + 1 < args.len() => {
                out.dump_shot = Some(args[i + 1].clone());
                i += 2;
            }
            "--focus" if i + 1 < args.len() => {
                out.focus_target = Some(args[i + 1].clone());
                i += 2;
            }
            "--mon-size" if i + 1 < args.len() => {
                if let Some((a, b)) = args[i + 1].to_ascii_lowercase().split_once('x') {
                    if let (Ok(w), Ok(h)) = (a.parse::<i32>(), b.parse::<i32>()) {
                        out.mon_w = w.clamp(320, 7680);
                        out.mon_h = h.clamp(240, 4320);
                    }
                }
                i += 2;
            }
            "--diag-in" if i + 1 < args.len() => {
                out.diag_in = args[i + 1].parse::<f64>().unwrap_or(0.0).max(0.0);
                i += 2;
            }
            "--lang" if i + 1 < args.len() => {
                env::set_var("NC_UI_LANG", &args[i + 1]);
                i += 2;
            }
            "--pill-style" if i + 1 < args.len() => {
                out.pill_style = Some(args[i + 1].clone());
                i += 2;
            }
            "--focus-ring" if i + 1 < args.len() => {
                out.focus_ring = Some(args[i + 1].clone());
                i += 2;
            }
            _ => i += 1,
        }
    }
    out
}

fn spawn_broadway_for_shot() -> Option<Child> {
    let mut chosen_disp = 5u16;
    for d in 5u16..30 {
        if std::net::TcpListener::bind(("127.0.0.1", 8080 + d)).is_ok() {
            chosen_disp = d;
            break;
        }
    }
    let disp_arg = format!(":{chosen_disp}");
    let child = Command::new("gtk4-broadwayd")
        .arg(&disp_arg)
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .spawn()
        .ok()?;
    env::set_var("GDK_BACKEND", "broadway");
    env::set_var("BROADWAY_DISPLAY", &disp_arg);
    let port = 8080 + chosen_disp;
    let t0 = Instant::now();
    while t0.elapsed() < Duration::from_secs(2) {
        if std::net::TcpStream::connect_timeout(
            &std::net::SocketAddr::from(([127, 0, 0, 1], port)),
            Duration::from_millis(50),
        )
        .is_ok()
        {
            break;
        }
        std::thread::sleep(Duration::from_millis(20));
    }
    Some(child)
}

type FocusKey = (u64, String, String, Vec<(String, u64)>);

fn compositor_focus_key(snap: &CompositorSnapshot) -> FocusKey {
    let mut active_ws: Vec<(String, u64)> = snap
        .workspaces
        .iter()
        .filter(|w| w.is_active || w.is_focused)
        .map(|w| (w.output.clone(), w.id))
        .collect();
    active_ws.sort();
    (
        snap.focus_seq,
        snap.focused_output.clone(),
        snap.focused_app_id.clone(),
        active_ws,
    )
}

struct AppState {
    style: BarStyle,
    bar_cfg: Value,
    css_provider: *mut c_void,
    windows: Vec<Rc<RefCell<BarWindow>>>,
    bus: Rc<StateBus>,
    comp: Arc<Mutex<CompositorSnapshot>>,
    status_shared: Arc<Mutex<(String, usize, bool)>>,
    last_target: Rc<RefCell<String>>,
    cmd_queue: Arc<Mutex<VecDeque<BarCommand>>>,
    dirty: Arc<AtomicBool>,
    last_focus_key: Option<FocusKey>,
}

impl AppState {
    unsafe fn apply_css(&self) {
        let css = build_bar_css(&self.style, &self.bar_cfg);
        let cc = cstr(&css);
        gtk_css_provider_load_from_string(self.css_provider, cc.as_ptr());
    }

    unsafe fn sync_windows(&mut self) {
        let store = self.bus.store.lock().unwrap().clone_light();
        let comp_snap = self.comp.lock().unwrap().clone();
        let fkey = compositor_focus_key(&comp_snap);
        if let Some(ref prev) = self.last_focus_key {
            let switched = prev.0 != fkey.0
                || prev.1 != fkey.1
                || prev.3 != fkey.3
                || (!fkey.2.is_empty() && prev.2 != fkey.2);
            if switched {
                ui::notify_popup_compositor_switch();
            }
        }
        self.last_focus_key = Some(fkey);
        for w in &self.windows {
            w.borrow_mut().sync_all(&store, &comp_snap, &self.style);
        }
        let snap = shared_status_snapshot(&self.windows, &self.comp);
        *self.status_shared.lock().unwrap() = snap;
    }

    unsafe fn rebuild_monitors(&mut self) {
        for w in self.windows.drain(..) {
            w.borrow_mut().destroy();
        }
        let disp = gdk_display_get_default();
        if disp.is_null() {
            return;
        }
        let model = gdk_display_get_monitors(disp);
        let n = g_list_model_get_n_items(model);
        let last_t = Rc::clone(&self.last_target);
        let on_last: Rc<dyn Fn(&str)> = Rc::new(move |id| {
            *last_t.borrow_mut() = id.to_string();
        });
        let bus_rc = Rc::clone(&self.bus);
        let wake_cb: Rc<dyn Fn(&str)> = Rc::new(move |id| {
            bus_rc.wake_modules(&[id.to_string()]);
        });

        if n == 0 {
            let bw = BarWindow::new(
                &self.bar_cfg,
                &self.style,
                ptr::null_mut(),
                String::new(),
                (1920, 1080, 0, 0),
                false,
                on_last,
                wake_cb,
            );
            self.windows.push(bw);
        } else {
            for i in 0..n {
                let mon = g_list_model_get_item(model, i);
                if mon.is_null() {
                    continue;
                }
                let (out_name, dims) = monitor_info(mon);
                let bw = BarWindow::new(
                    &self.bar_cfg,
                    &self.style,
                    mon,
                    out_name,
                    dims,
                    false,
                    Rc::clone(&on_last),
                    Rc::clone(&wake_cb),
                );
                g_object_unref(mon);
                self.windows.push(bw);
            }
        }
        self.sync_windows();
    }

    fn pick_focus_window(&self) -> Option<Rc<RefCell<BarWindow>>> {
        let foc_out = self.comp.lock().unwrap().focused_output.clone();
        if !foc_out.is_empty() {
            if let Some(w) = self.windows.iter().find(|w| w.borrow().output_name == foc_out) {
                return Some(Rc::clone(w));
            }
        }
        self.windows.first().cloned()
    }

    unsafe fn drain_commands(&mut self) {
        let cmds: Vec<BarCommand> = {
            let mut q = self.cmd_queue.lock().unwrap();
            q.drain(..).collect()
        };
        for cmd in cmds {
            match cmd {
                BarCommand::Reload => {
                    self.style = load_bar_style();
                    self.bar_cfg = load_bar_jsonc(self.style.waybar_compat);
                    self.apply_css();
                    let specs = collect_module_specs(&self.bar_cfg);
                    self.bus.update_config(specs, self.style.clone());
                    for w in &self.windows {
                        w.borrow_mut().apply_config(&self.bar_cfg, &self.style);
                    }
                    self.dirty.store(true, Ordering::Relaxed);
                }
                BarCommand::ReloadCss => {
                    self.style = load_bar_style();
                    self.apply_css();
                    self.dirty.store(true, Ordering::Relaxed);
                }
                BarCommand::Refresh(mods) => {
                    self.bus.wake_modules(&mods);
                }
                BarCommand::Signal(num) => {
                    self.bus.wake_signal(num);
                }
                BarCommand::FocusExit => {
                    for w in &self.windows {
                        w.borrow_mut().exit_focus();
                    }
                }
                BarCommand::FocusEnter(tgt) => {
                    for w in &self.windows {
                        w.borrow_mut().exit_focus();
                    }
                    let resolved = if tgt == "last" {
                        self.last_target.borrow().clone()
                    } else {
                        tgt
                    };
                    if let Some(w) = self.pick_focus_window() {
                        w.borrow_mut().enter_focus(&resolved);
                    }
                }
                BarCommand::FocusToggle(tgt) => {
                    let any_foc = self.windows.iter().any(|w| w.borrow().kbd_focused);
                    for w in &self.windows {
                        w.borrow_mut().exit_focus();
                    }
                    if !any_foc {
                        let resolved = if tgt == "last" {
                            self.last_target.borrow().clone()
                        } else {
                            tgt
                        };
                        if let Some(w) = self.pick_focus_window() {
                            w.borrow_mut().enter_focus(&resolved);
                        }
                    }
                }
            }
        }
        if self.dirty.swap(false, Ordering::Relaxed) {
            self.sync_windows();
        } else {
            let snap = shared_status_snapshot(&self.windows, &self.comp);
            *self.status_shared.lock().unwrap() = snap;
        }
    }
}

trait CloneLight {
    fn clone_light(&self) -> Self;
}

impl CloneLight for collectors::StateStore {
    fn clone_light(&self) -> Self {
        Self {
            pills: self.pills.clone(),
            disk_sync: self.disk_sync.clone(),
        }
    }
}

static mut GLOBAL_APP: *const RefCell<AppState> = ptr::null();
static mut GLOBAL_LOOP: *mut c_void = ptr::null_mut();
static IDLE_QUEUED: AtomicBool = AtomicBool::new(false);

extern "C" fn idle_flush_cb(_data: *mut c_void) -> c_int {
    IDLE_QUEUED.store(false, Ordering::Release);
    unsafe {
        if !GLOBAL_APP.is_null() {
            (*GLOBAL_APP).borrow_mut().drain_commands();
        }
    }
    0
}

fn schedule_ui_flush() {
    if !IDLE_QUEUED.swap(true, Ordering::AcqRel) {
        unsafe {
            g_idle_add(idle_flush_cb, ptr::null_mut());
        }
    }
}

extern "C" fn on_monitors_changed(
    _model: *mut c_void,
    _pos: c_uint,
    _removed: c_uint,
    _added: c_uint,
    _data: *mut c_void,
) {
    unsafe {
        if !GLOBAL_APP.is_null() {
            (*GLOBAL_APP).borrow_mut().rebuild_monitors();
        }
    }
}

extern "C" fn on_sig_quit(_data: *mut c_void) -> c_int {
    unsafe {
        if !GLOBAL_LOOP.is_null() {
            g_main_loop_quit(GLOBAL_LOOP);
        }
    }
    0
}

extern "C" fn on_sig_reload(_data: *mut c_void) -> c_int {
    unsafe {
        if !GLOBAL_APP.is_null() {
            (*GLOBAL_APP)
                .borrow()
                .cmd_queue
                .lock()
                .unwrap()
                .push_back(BarCommand::Reload);
            schedule_ui_flush();
        }
    }
    1
}

extern "C" fn on_rt_signal(data: *mut c_void) -> c_int {
    let num = data as usize as i32;
    unsafe {
        if !GLOBAL_APP.is_null() {
            (*GLOBAL_APP)
                .borrow()
                .cmd_queue
                .lock()
                .unwrap()
                .push_back(BarCommand::Signal(num));
            schedule_ui_flush();
        }
    }
    1
}

extern "C" fn on_clock_alias_tick(_data: *mut c_void) -> c_int {
    unsafe {
        if !GLOBAL_APP.is_null() {
            (*GLOBAL_APP).borrow().dirty.store(true, Ordering::Relaxed);
            schedule_ui_flush();
        }
    }
    1
}

fn run_dump_shot(cli: &CliArgs, out_path: &str) -> i32 {
    let mut bw_proc = spawn_broadway_for_shot();
    if unsafe { gtk_init_check() } == 0 {
        eprintln!("nc-bar: gtk_init_check() failed for --dump-shot");
        if let Some(ref mut ch) = bw_proc {
            let _ = ch.kill();
            let _ = ch.wait();
        }
        return 1;
    }

    let mut style = load_bar_style();
    style.animations = false; // deterministic static capture (no mid-pulse 0% frame)
    if let Some(ref ps) = cli.pill_style {
        style.pill_style = ps.clone();
    }
    if let Some(ref fr) = cli.focus_ring {
        style.focus_ring_style = fr.clone();
    }
    let bar_cfg = load_bar_jsonc(style.waybar_compat);
    let specs = collect_module_specs(&bar_cfg);
    let stop = Arc::new(AtomicBool::new(false));
    let comp = Arc::new(Mutex::new(CompositorSnapshot::default()));
    start_compositor_stream(Arc::clone(&comp), Arc::clone(&stop), || {});
    let bus = StateBus::start(specs.clone(), style.clone(), Arc::clone(&comp), Arc::clone(&stop), || {});

    // Wait briefly until first sample round populates pills, then trigger 1 CPU delta tick.
    let expected = specs.len().saturating_sub(1).min(8);
    let t0 = Instant::now();
    while t0.elapsed() < Duration::from_millis(1200) {
        let got = bus.store.lock().unwrap().pills.len();
        if got >= expected && t0.elapsed() >= Duration::from_millis(200) {
            break;
        }
        std::thread::sleep(Duration::from_millis(25));
    }
    std::thread::sleep(Duration::from_millis(80));
    bus.wake_modules(&["cpu".into()]);
    std::thread::sleep(Duration::from_millis(60));

    let (w_mm, h_mm) = if cli.diag_in > 0.0 {
        let hyp = (cli.mon_w as f64).hypot(cli.mon_h as f64);
        let d_mm = cli.diag_in * 25.4;
        (((cli.mon_w as f64 / hyp) * d_mm).round() as i32, ((cli.mon_h as f64 / hyp) * d_mm).round() as i32)
    } else {
        (0, 0)
    };
    let density = density_class_for_monitor(cli.mon_w, cli.mon_h, w_mm, h_mm);
    let base_h = bar_cfg.get("height").and_then(Value::as_i64).unwrap_or(36) as i32;
    let eff_h = effective_bar_height(base_h, density);

    let ok = unsafe {
        let disp = gdk_display_get_default();
        let prov = gtk_css_provider_new();
        let css = build_bar_css(&style, &bar_cfg);
        let cc = cstr(&css);
        gtk_css_provider_load_from_string(prov, cc.as_ptr());
        gtk_style_context_add_provider_for_display(disp, prov, GTK_STYLE_PROVIDER_PRIORITY_APPLICATION + 10);

        let bw = BarWindow::new(
            &bar_cfg,
            &style,
            ptr::null_mut(),
            String::new(),
            (cli.mon_w, cli.mon_h, w_mm, h_mm),
            true,
            Rc::new(|_| {}),
            Rc::new(|_| {}),
        );
        {
            let store = bus.store.lock().unwrap().clone_light();
            let csnap = comp.lock().unwrap().clone();
            let mut b = bw.borrow_mut();
            b.sync_all(&store, &csnap, &style);
            if let Some(ref ft) = cli.focus_target {
                b.enter_focus(ft);
            }
        }
        let win = bw.borrow().win;
        let saved = render_window_to_png(win, cli.mon_w, eff_h, out_path);
        bw.borrow_mut().destroy();
        g_object_unref(prov);
        saved
    };

    bus.stop();
    stop.store(true, Ordering::Relaxed);
    if let Some(ref mut ch) = bw_proc {
        let _ = ch.kill();
        let _ = ch.wait();
    }
    if ok {
        println!("nc-bar: saved screenshot ({}x{}px) -> {out_path}", cli.mon_w, eff_h);
        0
    } else {
        eprintln!("nc-bar: failed to save screenshot -> {out_path}");
        1
    }
}

fn main() {
    set_process_name("nc-bar");
    // Avoid mapping ~200+ MB of Vulkan/GL GPU driver & RT shader threads into a 38px flat text bar.
    if env::var_os("GSK_RENDERER").filter(|v| !v.is_empty()).is_none() {
        env::set_var("GSK_RENDERER", "cairo");
    }
    let cli = parse_args();

    if cli.check_layer_shell {
        if unsafe { gtk_init_check() } == 0 {
            eprintln!("gtk_init_check=false");
            process::exit(1);
        }
        let sup = unsafe { gtk_layer_is_supported() != 0 };
        println!("gtk4_layer_shell_supported={sup}");
        process::exit(i32::from(!sup));
    }

    if let Some(ref out_path) = cli.dump_shot {
        process::exit(run_dump_shot(&cli, out_path));
    }

    let _lock = match try_flock_exclusive(&bar_lock_path()) {
        Ok(Some(f)) => f,
        Ok(None) => {
            eprintln!("nc-bar: already running");
            process::exit(0);
        }
        Err(e) => {
            eprintln!("nc-bar: lock error: {e}");
            process::exit(1);
        }
    };

    if unsafe { gtk_init_check() } == 0 {
        eprintln!("nc-bar: failed to initialize GTK4 display");
        process::exit(1);
    }

    let style = load_bar_style();
    let bar_cfg = load_bar_jsonc(style.waybar_compat);
    let specs = collect_module_specs(&bar_cfg);
    let has_clock_alias = ["modules-left", "modules-center", "modules-right"]
        .iter()
        .any(|k| config::collect_module_list(&bar_cfg, k).iter().any(|m| m == "clock"));

    let stop = Arc::new(AtomicBool::new(false));
    let dirty = Arc::new(AtomicBool::new(true));
    let comp = Arc::new(Mutex::new(CompositorSnapshot::default()));
    let cmd_queue = Arc::new(Mutex::new(VecDeque::<BarCommand>::new()));
    let status_shared = Arc::new(Mutex::new((String::from("generic"), 0usize, false)));

    let bus_dirty = Arc::clone(&dirty);
    let bus = Rc::new(StateBus::start(
        specs,
        style.clone(),
        Arc::clone(&comp),
        Arc::clone(&stop),
        move || {
            bus_dirty.store(true, Ordering::Relaxed);
            schedule_ui_flush();
        },
    ));

    let comp_dirty = Arc::clone(&dirty);
    let comp_q = Arc::clone(&cmd_queue);
    start_compositor_stream(Arc::clone(&comp), Arc::clone(&stop), move || {
        comp_dirty.store(true, Ordering::Relaxed);
        comp_q
            .lock()
            .unwrap()
            .push_back(BarCommand::Refresh(vec!["kb_layout".into()]));
        schedule_ui_flush();
    });

    let ipc_q = Arc::clone(&cmd_queue);
    let ipc_st = Arc::clone(&status_shared);
    let ipc_srv = match IpcServer::start(
        bar_socket_path(),
        move |cmd| {
            ipc_q.lock().unwrap().push_back(cmd);
            schedule_ui_flush();
        },
        move || {
            let (c, w, f) = ipc_st.lock().unwrap().clone();
            IpcStatus { compositor: c, windows: w, focused: f }
        },
    ) {
        Ok(s) => Some(s),
        Err(e) => {
            eprintln!("nc-bar: IPC bind error: {e}");
            None
        }
    };

    unsafe {
        let disp = gdk_display_get_default();
        let css_provider = gtk_css_provider_new();
        gtk_style_context_add_provider_for_display(
            disp,
            css_provider,
            GTK_STYLE_PROVIDER_PRIORITY_APPLICATION + 10,
        );

        let app = Box::new(RefCell::new(AppState {
            style,
            bar_cfg,
            css_provider,
            windows: Vec::new(),
            bus: Rc::clone(&bus),
            comp: Arc::clone(&comp),
            status_shared: Arc::clone(&status_shared),
            last_target: Rc::new(RefCell::new(String::from("custom/settings"))),
            cmd_queue: Arc::clone(&cmd_queue),
            dirty: Arc::clone(&dirty),
            last_focus_key: None,
        }));
        app.borrow().apply_css();
        app.borrow_mut().rebuild_monitors();
        let app_ptr = Box::into_raw(app);
        GLOBAL_APP = app_ptr;

        let monitors = gdk_display_get_monitors(disp);
        g_signal_connect_data(
            monitors,
            c"items-changed".as_ptr(),
            std::mem::transmute::<
                extern "C" fn(*mut c_void, c_uint, c_uint, c_uint, *mut c_void),
                GCallback,
            >(on_monitors_changed),
            ptr::null_mut(),
            None,
            0,
        );

        g_unix_signal_add(libc::SIGTERM, on_sig_quit, ptr::null_mut());
        g_unix_signal_add(libc::SIGINT, on_sig_quit, ptr::null_mut());
        g_unix_signal_add(libc::SIGUSR2, on_sig_reload, ptr::null_mut());
        let rtmin = libc::SIGRTMIN();
        for n in 1..=19 {
            g_unix_signal_add(rtmin + n, on_rt_signal, n as usize as *mut c_void);
        }
        if has_clock_alias {
            g_timeout_add(1000, on_clock_alias_tick, ptr::null_mut());
        }

        let lp = g_main_loop_new(ptr::null_mut(), 0);
        GLOBAL_LOOP = lp;
        g_main_loop_run(lp);

        GLOBAL_LOOP = ptr::null_mut();
        g_main_loop_unref(lp);

        stop.store(true, Ordering::Relaxed);
        bus.stop();
        if let Some(srv) = ipc_srv {
            srv.stop();
        }
        GLOBAL_APP = ptr::null();
        let mut owned = Box::from_raw(app_ptr);
        for w in owned.get_mut().windows.drain(..) {
            w.borrow_mut().destroy();
        }
        g_object_unref(css_provider);
    }
}

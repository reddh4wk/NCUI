//! Minimal ABI-stable GTK4 + `gtk4-layer-shell` FFI for `nc-video-wallpaper`.

use libc::{c_char, c_int, c_uint, c_void, size_t};

pub const GDK_MEMORY_R8G8B8: c_int = 7; // GTK 4.0+ opaque 3-byte RGB
pub const GTK_CONTENT_FIT_FILL: c_int = 0;

pub const LAYER_BACKGROUND: c_int = 0;
pub const EDGE_LEFT: c_int = 0;
pub const EDGE_RIGHT: c_int = 1;
pub const EDGE_TOP: c_int = 2;
pub const EDGE_BOTTOM: c_int = 3;
pub const KEYBOARD_NONE: c_int = 0;

#[repr(C)]
#[derive(Clone, Copy, Default)]
pub struct GdkRectangle {
    pub x: c_int,
    pub y: c_int,
    pub width: c_int,
    pub height: c_int,
}

pub type GSourceFunc = extern "C" fn(user_data: *mut c_void) -> c_int;
pub type GDestroyNotify = extern "C" fn(data: *mut c_void);

extern "C" {
    pub fn gtk_init_check() -> c_int;
    pub fn gtk_window_new() -> *mut c_void;
    pub fn gtk_window_set_title(win: *mut c_void, title: *const c_char);
    pub fn gtk_window_set_child(win: *mut c_void, child: *mut c_void);
    pub fn gtk_window_present(win: *mut c_void);
    pub fn gtk_window_destroy(win: *mut c_void);

    pub fn gtk_picture_new() -> *mut c_void;
    pub fn gtk_picture_set_paintable(pic: *mut c_void, paintable: *mut c_void);
    pub fn gtk_picture_set_content_fit(pic: *mut c_void, fit: c_int);
    pub fn gtk_picture_set_can_shrink(pic: *mut c_void, can_shrink: c_int);

    pub fn gdk_display_get_default() -> *mut c_void;
    pub fn gdk_display_get_monitors(disp: *mut c_void) -> *mut c_void;
    pub fn g_list_model_get_n_items(model: *mut c_void) -> c_uint;
    pub fn g_list_model_get_item(model: *mut c_void, pos: c_uint) -> *mut c_void;
    pub fn gdk_monitor_get_geometry(mon: *mut c_void, geom: *mut GdkRectangle);
    pub fn gdk_monitor_get_connector(mon: *mut c_void) -> *const c_char;
    pub fn gdk_monitor_get_model(mon: *mut c_void) -> *const c_char;

    pub fn g_bytes_new_with_free_func(
        data: *const c_void,
        size: size_t,
        free_func: GDestroyNotify,
        user_data: *mut c_void,
    ) -> *mut c_void;
    pub fn g_bytes_unref(bytes: *mut c_void);
    pub fn gdk_memory_texture_new(
        width: c_int,
        height: c_int,
        format: c_int,
        bytes: *mut c_void,
        stride: size_t,
    ) -> *mut c_void;
    pub fn g_object_unref(obj: *mut c_void);

    pub fn g_main_loop_new(ctx: *mut c_void, is_running: c_int) -> *mut c_void;
    pub fn g_main_loop_run(lp: *mut c_void);
    pub fn g_main_loop_quit(lp: *mut c_void);
    pub fn g_main_loop_unref(lp: *mut c_void);
    pub fn g_idle_add(func: GSourceFunc, data: *mut c_void) -> c_uint;
    pub fn g_unix_signal_add(signum: c_int, func: GSourceFunc, data: *mut c_void) -> c_uint;

    pub fn gtk_layer_is_supported() -> c_int;
    pub fn gtk_layer_init_for_window(win: *mut c_void);
    pub fn gtk_layer_set_layer(win: *mut c_void, layer: c_int);
    pub fn gtk_layer_set_exclusive_zone(win: *mut c_void, zone: c_int);
    pub fn gtk_layer_set_keyboard_mode(win: *mut c_void, mode: c_int);
    pub fn gtk_layer_set_namespace(win: *mut c_void, ns: *const c_char);
    pub fn gtk_layer_set_anchor(win: *mut c_void, edge: c_int, anchor: c_int);
    pub fn gtk_layer_set_monitor(win: *mut c_void, mon: *mut c_void);
}

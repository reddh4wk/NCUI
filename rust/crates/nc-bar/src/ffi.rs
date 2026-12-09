//! Minimal ABI-stable C FFI for GTK4, `gtk4-layer-shell`, Cairo, Pango, GSK, and GLib.

#![allow(dead_code)]

use libc::{c_char, c_double, c_int, c_uint, c_ulong, c_void};

pub const GTK_ORIENTATION_HORIZONTAL: c_int = 0;
pub const GTK_STYLE_PROVIDER_PRIORITY_APPLICATION: c_uint = 600;
pub const GTK_EVENT_CONTROLLER_SCROLL_VERTICAL: c_uint = 1 << 0;
pub const GTK_EVENT_CONTROLLER_SCROLL_DISCRETE: c_uint = 1 << 2;
pub const PANGO_ELLIPSIZE_END: c_int = 3;
pub const PANGO_WEIGHT_NORMAL: c_int = 400;
pub const PANGO_SCALE: f64 = 1024.0;
pub const GDK_SHIFT_MASK: c_uint = 1 << 0;
pub const GDK_CONTROL_MASK: c_uint = 1 << 2;

pub const LAYER_BOTTOM: c_int = 1;
pub const LAYER_TOP: c_int = 2;
pub const LAYER_OVERLAY: c_int = 3;
pub const EDGE_LEFT: c_int = 0;
pub const EDGE_RIGHT: c_int = 1;
pub const EDGE_TOP: c_int = 2;
pub const EDGE_BOTTOM: c_int = 3;
pub const KEYBOARD_NONE: c_int = 0;
pub const KEYBOARD_EXCLUSIVE: c_int = 1;

// Common GDK keyvals (X11/keysymdef, identical across GTK3/GTK4)
pub const KEY_ESCAPE: c_uint = 0xff1b;
pub const KEY_TAB: c_uint = 0xff09;
pub const KEY_ISO_LEFT_TAB: c_uint = 0xfe20;
pub const KEY_RETURN: c_uint = 0xff0d;
pub const KEY_KP_ENTER: c_uint = 0xff8d;
pub const KEY_SPACE: c_uint = 0x0020;
pub const KEY_HOME: c_uint = 0xff50;
pub const KEY_LEFT: c_uint = 0xff51;
pub const KEY_UP: c_uint = 0xff52;
pub const KEY_RIGHT: c_uint = 0xff53;
pub const KEY_DOWN: c_uint = 0xff54;
pub const KEY_END: c_uint = 0xff57;
pub const KEY_MENU: c_uint = 0xff67;
pub const KEY_PLUS: c_uint = 0x002b;
pub const KEY_EQUAL: c_uint = 0x003d;
pub const KEY_MINUS: c_uint = 0x002d;
pub const KEY_SLASH: c_uint = 0x002f;
pub const KEY_F_LOWER: c_uint = 0x0066;
pub const KEY_F_UPPER: c_uint = 0x0046;
pub const KEY_KP_ADD: c_uint = 0xffab;
pub const KEY_KP_SUBTRACT: c_uint = 0xffad;

#[repr(C)]
#[derive(Clone, Copy, Default)]
pub struct GdkRectangle {
    pub x: c_int,
    pub y: c_int,
    pub width: c_int,
    pub height: c_int,
}

#[repr(C)]
#[derive(Clone, Copy, Default)]
pub struct GrapheneRect {
    pub x: f32,
    pub y: f32,
    pub width: f32,
    pub height: f32,
}

#[repr(C)]
#[derive(Clone, Copy, Default)]
pub struct PangoRectangle {
    pub x: c_int,
    pub y: c_int,
    pub width: c_int,
    pub height: c_int,
}

#[repr(C)]
pub struct PangoAttribute {
    pub klass: *const c_void,
    pub start_index: c_uint,
    pub end_index: c_uint,
}

pub type GSourceFunc = extern "C" fn(user_data: *mut c_void) -> c_int;
pub type GCallback = unsafe extern "C" fn();
pub type GDestroyNotify = extern "C" fn(data: *mut c_void);
pub type GtkDrawingAreaDrawFunc =
    extern "C" fn(area: *mut c_void, cr: *mut c_void, width: c_int, height: c_int, data: *mut c_void);

extern "C" {
    // GTK4 init & core widgets
    pub fn gtk_init_check() -> c_int;
    pub fn gtk_window_new() -> *mut c_void;
    pub fn gtk_window_set_title(win: *mut c_void, title: *const c_char);
    pub fn gtk_window_set_decorated(win: *mut c_void, setting: c_int);
    pub fn gtk_window_set_default_size(win: *mut c_void, width: c_int, height: c_int);
    pub fn gtk_window_set_child(win: *mut c_void, child: *mut c_void);
    pub fn gtk_window_present(win: *mut c_void);
    pub fn gtk_window_destroy(win: *mut c_void);

    pub fn gtk_widget_set_name(w: *mut c_void, name: *const c_char);
    pub fn gtk_widget_set_visible(w: *mut c_void, visible: c_int);
    pub fn gtk_widget_get_visible(w: *mut c_void) -> c_int;
    pub fn gtk_widget_set_size_request(w: *mut c_void, width: c_int, height: c_int);
    pub fn gtk_widget_set_hexpand(w: *mut c_void, expand: c_int);
    pub fn gtk_widget_set_vexpand(w: *mut c_void, expand: c_int);
    pub fn gtk_widget_set_valign(w: *mut c_void, align: c_int);
    pub fn gtk_widget_set_halign(w: *mut c_void, align: c_int);
    pub fn gtk_widget_add_css_class(w: *mut c_void, css_class: *const c_char);
    pub fn gtk_widget_remove_css_class(w: *mut c_void, css_class: *const c_char);
    pub fn gtk_widget_has_css_class(w: *mut c_void, css_class: *const c_char) -> c_int;
    pub fn gtk_widget_get_parent(w: *mut c_void) -> *mut c_void;
    pub fn gtk_widget_set_tooltip_markup(w: *mut c_void, markup: *const c_char);
    pub fn gtk_widget_set_tooltip_text(w: *mut c_void, text: *const c_char);
    pub fn gtk_widget_set_has_tooltip(w: *mut c_void, has_tooltip: c_int);
    pub fn gtk_widget_set_focusable(w: *mut c_void, focusable: c_int);
    pub fn gtk_widget_set_cursor_from_name(w: *mut c_void, name: *const c_char);
    pub fn gtk_widget_add_controller(w: *mut c_void, controller: *mut c_void);
    pub fn gtk_widget_queue_draw(w: *mut c_void);
    pub fn gtk_widget_queue_resize(w: *mut c_void);
    pub fn gtk_widget_get_width(w: *mut c_void) -> c_int;
    pub fn gtk_widget_get_height(w: *mut c_void) -> c_int;
    pub fn gtk_widget_realize(w: *mut c_void);
    pub fn gtk_widget_get_realized(w: *mut c_void) -> c_int;
    pub fn gtk_widget_measure(
        w: *mut c_void,
        orientation: c_int,
        for_size: c_int,
        minimum: *mut c_int,
        natural: *mut c_int,
        min_base: *mut c_int,
        nat_base: *mut c_int,
    );
    pub fn gtk_widget_allocate(w: *mut c_void, width: c_int, height: c_int, baseline: c_int, transform: *mut c_void);
    pub fn gtk_widget_get_first_child(w: *mut c_void) -> *mut c_void;
    pub fn gtk_widget_get_next_sibling(w: *mut c_void) -> *mut c_void;
    pub fn gtk_widget_get_pango_context(w: *mut c_void) -> *mut c_void;

    pub fn gtk_box_new(orientation: c_int, spacing: c_int) -> *mut c_void;
    pub fn gtk_box_set_spacing(box_w: *mut c_void, spacing: c_int);
    pub fn gtk_box_append(box_w: *mut c_void, child: *mut c_void);
    pub fn gtk_box_remove(box_w: *mut c_void, child: *mut c_void);

    pub fn gtk_center_box_new() -> *mut c_void;
    pub fn gtk_center_box_set_start_widget(cb: *mut c_void, child: *mut c_void);
    pub fn gtk_center_box_set_center_widget(cb: *mut c_void, child: *mut c_void);
    pub fn gtk_center_box_set_end_widget(cb: *mut c_void, child: *mut c_void);

    pub fn gtk_label_new(text: *const c_char) -> *mut c_void;
    pub fn gtk_label_set_text(label: *mut c_void, text: *const c_char);
    pub fn gtk_label_set_markup(label: *mut c_void, markup: *const c_char);
    pub fn gtk_label_set_attributes(label: *mut c_void, attrs: *mut c_void);
    pub fn gtk_label_set_single_line_mode(label: *mut c_void, single: c_int);
    pub fn gtk_label_set_max_width_chars(label: *mut c_void, n_chars: c_int);
    pub fn gtk_label_set_ellipsize(label: *mut c_void, mode: c_int);
    pub fn gtk_label_set_yalign(label: *mut c_void, yalign: f32);
    pub fn gtk_label_get_layout(label: *mut c_void) -> *mut c_void;
    pub fn gtk_widget_set_overflow(w: *mut c_void, overflow: c_int);

    pub fn gtk_button_new() -> *mut c_void;
    pub fn gtk_button_set_child(btn: *mut c_void, child: *mut c_void);
    pub fn gtk_button_set_has_frame(btn: *mut c_void, has_frame: c_int);

    pub fn gtk_drawing_area_new() -> *mut c_void;
    pub fn gtk_drawing_area_set_draw_func(
        da: *mut c_void,
        func: Option<GtkDrawingAreaDrawFunc>,
        data: *mut c_void,
        destroy: Option<GDestroyNotify>,
    );

    // Event controllers & gestures
    pub fn gtk_gesture_click_new() -> *mut c_void;
    pub fn gtk_gesture_single_set_button(gesture: *mut c_void, button: c_uint);
    pub fn gtk_gesture_single_get_current_button(gesture: *mut c_void) -> c_uint;
    pub fn gtk_event_controller_motion_new() -> *mut c_void;
    pub fn gtk_event_controller_scroll_new(flags: c_uint) -> *mut c_void;
    pub fn gtk_event_controller_key_new() -> *mut c_void;
    pub fn gtk_event_controller_focus_new() -> *mut c_void;

    // CSS
    pub fn gtk_css_provider_new() -> *mut c_void;
    pub fn gtk_css_provider_load_from_string(provider: *mut c_void, data: *const c_char);
    pub fn gtk_style_context_add_provider_for_display(
        display: *mut c_void,
        provider: *mut c_void,
        priority: c_uint,
    );

    // Offscreen snapshot (--dump-shot)
    pub fn gtk_widget_paintable_new(widget: *mut c_void) -> *mut c_void;
    pub fn gtk_snapshot_new() -> *mut c_void;
    pub fn gdk_paintable_snapshot(paintable: *mut c_void, snapshot: *mut c_void, width: c_double, height: c_double);
    pub fn gtk_snapshot_to_node(snapshot: *mut c_void) -> *mut c_void;
    pub fn gsk_cairo_renderer_new() -> *mut c_void;
    pub fn gsk_renderer_realize_for_display(renderer: *mut c_void, display: *mut c_void, err: *mut *mut c_void) -> c_int;
    pub fn gsk_renderer_render_texture(renderer: *mut c_void, root: *mut c_void, viewport: *const GrapheneRect) -> *mut c_void;
    pub fn gsk_renderer_unrealize(renderer: *mut c_void);
    pub fn gsk_render_node_unref(node: *mut c_void);
    pub fn gdk_texture_save_to_png(tex: *mut c_void, filename: *const c_char) -> c_int;

    // GDK Display & Monitors
    pub fn gdk_display_get_default() -> *mut c_void;
    pub fn gdk_display_get_monitors(disp: *mut c_void) -> *mut c_void;
    pub fn g_list_model_get_n_items(model: *mut c_void) -> c_uint;
    pub fn g_list_model_get_item(model: *mut c_void, pos: c_uint) -> *mut c_void;
    pub fn gdk_monitor_get_geometry(mon: *mut c_void, geom: *mut GdkRectangle);
    pub fn gdk_monitor_get_width_mm(mon: *mut c_void) -> c_int;
    pub fn gdk_monitor_get_height_mm(mon: *mut c_void) -> c_int;
    pub fn gdk_monitor_get_connector(mon: *mut c_void) -> *const c_char;
    pub fn gdk_monitor_get_model(mon: *mut c_void) -> *const c_char;

    // GObject & GLib
    pub fn g_signal_connect_data(
        instance: *mut c_void,
        detailed_signal: *const c_char,
        c_handler: GCallback,
        data: *mut c_void,
        destroy_data: Option<GDestroyNotify>,
        connect_flags: c_int,
    ) -> c_ulong;
    pub fn g_object_ref(obj: *mut c_void) -> *mut c_void;
    pub fn g_object_unref(obj: *mut c_void);
    pub fn g_free(ptr: *mut c_void);
    pub fn g_main_loop_new(ctx: *mut c_void, is_running: c_int) -> *mut c_void;
    pub fn g_main_loop_run(lp: *mut c_void);
    pub fn g_main_loop_quit(lp: *mut c_void);
    pub fn g_main_loop_unref(lp: *mut c_void);
    pub fn g_main_context_default() -> *mut c_void;
    pub fn g_main_context_iteration(ctx: *mut c_void, may_block: c_int) -> c_int;
    pub fn g_main_context_pending(ctx: *mut c_void) -> c_int;
    pub fn g_idle_add(func: GSourceFunc, data: *mut c_void) -> c_uint;
    pub fn g_timeout_add(interval_ms: c_uint, func: GSourceFunc, data: *mut c_void) -> c_uint;
    pub fn g_source_remove(tag: c_uint) -> c_int;
    pub fn g_unix_signal_add(signum: c_int, func: GSourceFunc, data: *mut c_void) -> c_uint;

    // Pango markup & PUA icon scaling
    pub fn pango_parse_markup(
        markup_text: *const c_char,
        length: c_int,
        accel_marker: u32,
        attr_list: *mut *mut c_void,
        text: *mut *mut c_char,
        accel_char: *mut u32,
        error: *mut *mut c_void,
    ) -> c_int;
    pub fn pango_attr_list_new() -> *mut c_void;
    pub fn pango_attr_list_insert(list: *mut c_void, attr: *mut PangoAttribute);
    pub fn pango_attr_list_change(list: *mut c_void, attr: *mut PangoAttribute);
    pub fn pango_attr_list_unref(list: *mut c_void);
    pub fn pango_attr_scale_new(scale_factor: c_double) -> *mut PangoAttribute;
    pub fn pango_attr_rise_new(rise: c_int) -> *mut PangoAttribute;
    pub fn pango_attr_weight_new(weight: c_int) -> *mut PangoAttribute;
    pub fn pango_attr_font_features_new(features: *const c_char) -> *mut PangoAttribute;
    pub fn pango_context_get_font_description(ctx: *mut c_void) -> *const c_void;
    pub fn pango_font_description_to_string(desc: *const c_void) -> *mut c_char;
    pub fn pango_font_description_from_string(s: *const c_char) -> *mut c_void;
    pub fn pango_font_description_free(desc: *mut c_void);
    pub fn pango_layout_new(ctx: *mut c_void) -> *mut c_void;
    pub fn pango_cairo_create_layout(cr: *mut c_void) -> *mut c_void;
    pub fn pango_layout_set_font_description(lay: *mut c_void, desc: *mut c_void);
    pub fn pango_layout_set_attributes(lay: *mut c_void, attrs: *mut c_void);
    pub fn pango_layout_set_text(lay: *mut c_void, text: *const c_char, len: c_int);
    pub fn pango_layout_get_pixel_size(lay: *mut c_void, w: *mut c_int, h: *mut c_int);
    pub fn pango_layout_get_extents(
        lay: *mut c_void,
        ink: *mut PangoRectangle,
        logical: *mut PangoRectangle,
    );
    pub fn pango_layout_get_baseline(lay: *mut c_void) -> c_int;
    pub fn pango_cairo_show_layout(cr: *mut c_void, lay: *mut c_void);

    // Cairo (for DiskSyncBarModule capsule bar)
    pub fn cairo_save(cr: *mut c_void);
    pub fn cairo_restore(cr: *mut c_void);
    pub fn cairo_new_sub_path(cr: *mut c_void);
    pub fn cairo_close_path(cr: *mut c_void);
    pub fn cairo_arc(cr: *mut c_void, xc: c_double, yc: c_double, r: c_double, a1: c_double, a2: c_double);
    pub fn cairo_rectangle(cr: *mut c_void, x: c_double, y: c_double, w: c_double, h: c_double);
    pub fn cairo_clip(cr: *mut c_void);
    pub fn cairo_set_source_rgba(cr: *mut c_void, r: c_double, g: c_double, b: c_double, a: c_double);
    pub fn cairo_set_line_width(cr: *mut c_void, w: c_double);
    pub fn cairo_fill(cr: *mut c_void);
    pub fn cairo_fill_preserve(cr: *mut c_void);
    pub fn cairo_stroke(cr: *mut c_void);
    pub fn cairo_move_to(cr: *mut c_void, x: c_double, y: c_double);
    pub fn cairo_line_to(cr: *mut c_void, x: c_double, y: c_double);
    pub fn cairo_pattern_create_linear(x0: c_double, y0: c_double, x1: c_double, y1: c_double) -> *mut c_void;
    pub fn cairo_pattern_add_color_stop_rgba(pat: *mut c_void, offset: c_double, r: c_double, g: c_double, b: c_double, a: c_double);
    pub fn cairo_set_source(cr: *mut c_void, pat: *mut c_void);
    pub fn cairo_pattern_destroy(pat: *mut c_void);

    // gtk4-layer-shell
    pub fn gtk_layer_is_supported() -> c_int;
    pub fn gtk_layer_init_for_window(win: *mut c_void);
    pub fn gtk_layer_set_layer(win: *mut c_void, layer: c_int);
    pub fn gtk_layer_set_anchor(win: *mut c_void, edge: c_int, anchor: c_int);
    pub fn gtk_layer_set_margin(win: *mut c_void, edge: c_int, margin_size: c_int);
    pub fn gtk_layer_auto_exclusive_zone_enable(win: *mut c_void);
    pub fn gtk_layer_set_keyboard_mode(win: *mut c_void, mode: c_int);
    pub fn gtk_layer_set_monitor(win: *mut c_void, mon: *mut c_void);
    pub fn gtk_layer_set_namespace(win: *mut c_void, ns: *const c_char);
}

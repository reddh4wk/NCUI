//! Minimal ABI-stable C FFI to gdk-pixbuf-2.0, cairo, and pangocairo (zero struct layouts).

use libc::{c_char, c_double, c_int, c_uchar, c_void};
use std::ffi::CString;
use std::path::Path;

pub const CAIRO_FORMAT_RGB24: c_int = 1;
pub const CAIRO_FORMAT_A8: c_int = 2;
pub const CAIRO_STATUS_SUCCESS: c_int = 0;

#[repr(C)]
pub struct GdkPixbuf {
    _priv: [u8; 0],
}
#[repr(C)]
pub struct GError {
    pub domain: u32,
    pub code: c_int,
    pub message: *const c_char,
}
#[repr(C)]
pub struct CairoSurface {
    _priv: [u8; 0],
}
#[repr(C)]
pub struct CairoContext {
    _priv: [u8; 0],
}
#[repr(C)]
pub struct PangoLayout {
    _priv: [u8; 0],
}
#[repr(C)]
pub struct PangoFontDescription {
    _priv: [u8; 0],
}

extern "C" {
    fn gdk_pixbuf_new_from_file(filename: *const c_char, error: *mut *mut GError) -> *mut GdkPixbuf;
    fn gdk_pixbuf_apply_embedded_orientation(src: *mut GdkPixbuf) -> *mut GdkPixbuf;
    fn gdk_pixbuf_get_width(pb: *const GdkPixbuf) -> c_int;
    fn gdk_pixbuf_get_height(pb: *const GdkPixbuf) -> c_int;
    fn gdk_pixbuf_get_rowstride(pb: *const GdkPixbuf) -> c_int;
    fn gdk_pixbuf_get_n_channels(pb: *const GdkPixbuf) -> c_int;
    fn gdk_pixbuf_read_pixels(pb: *const GdkPixbuf) -> *const c_uchar;
    fn g_object_unref(obj: *mut c_void);
    fn g_error_free(err: *mut GError);

    fn cairo_image_surface_create(format: c_int, width: c_int, height: c_int) -> *mut CairoSurface;
    fn cairo_image_surface_create_for_data(
        data: *mut c_uchar,
        format: c_int,
        width: c_int,
        height: c_int,
        stride: c_int,
    ) -> *mut CairoSurface;
    fn cairo_format_stride_for_width(format: c_int, width: c_int) -> c_int;
    fn cairo_image_surface_get_data(surf: *mut CairoSurface) -> *mut c_uchar;
    fn cairo_image_surface_get_stride(surf: *mut CairoSurface) -> c_int;
    fn cairo_surface_flush(surf: *mut CairoSurface);
    fn cairo_surface_mark_dirty(surf: *mut CairoSurface);
    fn cairo_surface_write_to_png(surf: *mut CairoSurface, filename: *const c_char) -> c_int;
    fn cairo_surface_destroy(surf: *mut CairoSurface);

    fn cairo_create(target: *mut CairoSurface) -> *mut CairoContext;
    fn cairo_destroy(cr: *mut CairoContext);
    fn cairo_set_operator(cr: *mut CairoContext, op: c_int);
    fn cairo_paint(cr: *mut CairoContext);
    fn cairo_set_source_rgba(cr: *mut CairoContext, r: c_double, g: c_double, b: c_double, a: c_double);
    fn cairo_move_to(cr: *mut CairoContext, x: c_double, y: c_double);

    fn pango_font_description_from_string(s: *const c_char) -> *mut PangoFontDescription;
    fn pango_font_description_set_absolute_size(desc: *mut PangoFontDescription, size: c_double);
    fn pango_font_description_free(desc: *mut PangoFontDescription);
    fn pango_cairo_create_layout(cr: *mut CairoContext) -> *mut PangoLayout;
    fn pango_layout_set_font_description(layout: *mut PangoLayout, desc: *const PangoFontDescription);
    fn pango_layout_set_text(layout: *mut PangoLayout, text: *const c_char, length: c_int);
    fn pango_layout_get_pixel_size(layout: *mut PangoLayout, width: *mut c_int, height: *mut c_int);
    fn pango_cairo_show_layout(cr: *mut CairoContext, layout: *mut PangoLayout);
}

const CAIRO_OPERATOR_CLEAR: c_int = 0;
const CAIRO_OPERATOR_OVER: c_int = 2;
const PANGO_SCALE: f64 = 1024.0;

pub struct RgbImage {
    pub width: usize,
    pub height: usize,
    pub data: Vec<u8>, // tightly packed RGB (3 bytes/px)
}

pub fn load_rgb_image(path: &Path) -> Result<RgbImage, String> {
    let cpath = CString::new(path.as_os_str().as_encoded_bytes())
        .map_err(|_| "invalid NUL in path".to_string())?;
    let mut err: *mut GError = std::ptr::null_mut();
    let raw = unsafe { gdk_pixbuf_new_from_file(cpath.as_ptr(), &mut err) };
    if raw.is_null() {
        let msg = if !err.is_null() {
            let s = unsafe {
                if (*err).message.is_null() {
                    "unknown gdk-pixbuf error".to_string()
                } else {
                    std::ffi::CStr::from_ptr((*err).message)
                        .to_string_lossy()
                        .into_owned()
                }
            };
            unsafe { g_error_free(err) };
            s
        } else {
            "gdk_pixbuf_new_from_file returned NULL".to_string()
        };
        return Err(msg);
    }
    let oriented = unsafe { gdk_pixbuf_apply_embedded_orientation(raw) };
    unsafe { g_object_unref(raw as *mut c_void) };
    if oriented.is_null() {
        return Err("gdk_pixbuf_apply_embedded_orientation failed".to_string());
    }

    let (w, h, stride, nch, ptr) = unsafe {
        (
            gdk_pixbuf_get_width(oriented) as usize,
            gdk_pixbuf_get_height(oriented) as usize,
            gdk_pixbuf_get_rowstride(oriented) as usize,
            gdk_pixbuf_get_n_channels(oriented) as usize,
            gdk_pixbuf_read_pixels(oriented),
        )
    };
    if w == 0 || h == 0 || nch < 3 || ptr.is_null() {
        unsafe { g_object_unref(oriented as *mut c_void) };
        return Err("unsupported image dimensions or channels".to_string());
    }

    let mut data = vec![0u8; w * h * 3];
    for y in 0..h {
        let src_row = unsafe { std::slice::from_raw_parts(ptr.add(y * stride), w * nch) };
        let dst_row = &mut data[y * w * 3..(y + 1) * w * 3];
        if nch == 3 {
            dst_row.copy_from_slice(src_row);
        } else {
            for x in 0..w {
                let s = x * nch;
                let d = x * 3;
                dst_row[d] = src_row[s];
                dst_row[d + 1] = src_row[s + 1];
                dst_row[d + 2] = src_row[s + 2];
            }
        }
    }
    unsafe { g_object_unref(oriented as *mut c_void) };
    Ok(RgbImage { width: w, height: h, data })
}

pub struct GlyphMask {
    pub width: usize,
    pub height: usize,
    pub alpha: Vec<u8>,
}

pub struct GlyphRasterizer {
    surf: *mut CairoSurface,
    cr: *mut CairoContext,
    layout: *mut PangoLayout,
    desc: *mut PangoFontDescription,
    cap_w: usize,
    cap_h: usize,
}

impl GlyphRasterizer {
    pub fn new(family_chain: &str, size_px: f64, cap_w: usize, cap_h: usize) -> Self {
        let cw = cap_w.max(4);
        let ch = cap_h.max(4);
        let surf = unsafe { cairo_image_surface_create(CAIRO_FORMAT_A8, cw as c_int, ch as c_int) };
        let cr = unsafe { cairo_create(surf) };
        let layout = unsafe { pango_cairo_create_layout(cr) };
        let cfam = CString::new(family_chain).unwrap_or_else(|_| CString::new("monospace").unwrap());
        let desc = unsafe { pango_font_description_from_string(cfam.as_ptr()) };
        unsafe {
            pango_font_description_set_absolute_size(desc, size_px.max(1.0) * PANGO_SCALE);
            pango_layout_set_font_description(layout, desc);
        }
        Self { surf, cr, layout, desc, cap_w: cw, cap_h: ch }
    }

    pub fn rasterize(&mut self, glyph: char) -> GlyphMask {
        let mut utf8 = [0u8; 4];
        let s = glyph.encode_utf8(&mut utf8);
        unsafe {
            cairo_set_operator(self.cr, CAIRO_OPERATOR_CLEAR);
            cairo_paint(self.cr);
            cairo_set_operator(self.cr, CAIRO_OPERATOR_OVER);
            cairo_set_source_rgba(self.cr, 1.0, 1.0, 1.0, 1.0);
            cairo_move_to(self.cr, 0.0, 0.0);
            pango_layout_set_text(self.layout, s.as_ptr() as *const c_char, s.len() as c_int);
            let mut pw: c_int = 0;
            let mut ph: c_int = 0;
            pango_layout_get_pixel_size(self.layout, &mut pw, &mut ph);
            pango_cairo_show_layout(self.cr, self.layout);
            cairo_surface_flush(self.surf);

            let gw = (pw.max(0) as usize).min(self.cap_w);
            let gh = (ph.max(0) as usize).min(self.cap_h);
            if gw == 0 || gh == 0 {
                return GlyphMask { width: 0, height: 0, alpha: Vec::new() };
            }
            let stride = cairo_image_surface_get_stride(self.surf) as usize;
            let base = cairo_image_surface_get_data(self.surf);
            let mut alpha = vec![0u8; gw * gh];
            for y in 0..gh {
                let row = std::slice::from_raw_parts(base.add(y * stride), gw);
                alpha[y * gw..(y + 1) * gw].copy_from_slice(row);
            }
            GlyphMask { width: gw, height: gh, alpha }
        }
    }
}

impl Drop for GlyphRasterizer {
    fn drop(&mut self) {
        unsafe {
            pango_font_description_free(self.desc);
            g_object_unref(self.layout as *mut c_void);
            cairo_destroy(self.cr);
            cairo_surface_destroy(self.surf);
        }
    }
}

pub fn cairo_rgb24_stride(width: usize) -> usize {
    unsafe { cairo_format_stride_for_width(CAIRO_FORMAT_RGB24, width as c_int) as usize }
}

pub fn write_rgb24_png(buf: &mut [u8], width: usize, height: usize, stride: usize, path: &Path) -> Result<(), String> {
    let cpath = CString::new(path.as_os_str().as_encoded_bytes())
        .map_err(|_| "invalid NUL in output path".to_string())?;
    let surf = unsafe {
        cairo_image_surface_create_for_data(
            buf.as_mut_ptr(),
            CAIRO_FORMAT_RGB24,
            width as c_int,
            height as c_int,
            stride as c_int,
        )
    };
    if surf.is_null() {
        return Err("cairo_image_surface_create_for_data returned NULL".to_string());
    }
    let status = unsafe {
        cairo_surface_mark_dirty(surf);
        let st = cairo_surface_write_to_png(surf, cpath.as_ptr());
        cairo_surface_destroy(surf);
        st
    };
    if status != CAIRO_STATUS_SUCCESS {
        return Err(format!("cairo_surface_write_to_png failed (status={status})"));
    }
    Ok(())
}
